"""Export only the 1219756 IDs and timing data used by the Ocean game mode."""
from __future__ import print_function
import json
import hashlib
import os
import sys


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FITTING_FIELDS = ('visibilityDistCoeff', 'visibilityFactor', 'visibilityFactorByPlane',
                  'sonarSearchWorkTime', 'rlsSearchWorkTime', 'smokeGeneratorWorkTime',
                  'smokeGeneratorLifeTime','speedBoosterWorkTime','crashCrewWorkTime',
                  'airDefenseDispWorkTime','scoutWorkTime','GMIdealRadius','GSIdealRadius',
                  'GMMaxDist','GSMaxDist','GMShotDelay','GSShotDelay','GTShotDelay','shootShift',
                  'AAMaxDist','AAAura','SGRudderTime','burnProb','floodProb','burnTime','floodTime',
                  'airplanesPrepareTime','airplanesSpeed','airplanesAmmoCount','airplanesAntiAirAura',
                  'airplanesFighterVitalityTime','airplanesBomberVitalityTime','speedCoef',
                  'engineForwardUpTime','engineBackwardUpTime','visionTorpedoCoeff','visionXRayShipCoeff')


def spread_params(part, mount):
    """Native 1219756 reticle, in game world units. taperDist is in map metres."""
    values = {key: mount[key] for key in ('idealRadius','minRadius','idealDistance','delim',
                                           'radiusOnZero','radiusOnDelim','radiusOnMax')}
    values.update(taperDist=part['taperDist']/30., sigma=part['sigmaCount'],
                  normal=bool(part.get('normalDistribution', True)))
    if not (0 < values['delim'] < 1 and values['sigma'] > 0 and values['idealDistance'] > 0):
        raise ValueError('Invalid in-game dispersion profile')
    return values


def fire_control(obj, params):
    result = {}
    for key, row in obj['ShipUpgradeInfo'].items():
        if not isinstance(row,dict) or row.get('ucType') != '_Suo':
            continue
        for ref in row.get('components',{}).get('fireControl',[]):
            result[str(params[key]['id'])] = [obj[ref]['maxDistCoef'],obj[ref]['sigmaCountCoef']]
    return result


def aura_ranges(part):
    # Components.AirDefense adds one target slot per aura in the selected
    # artillery, atba and airDefense components, including combined mounts.
    result = []
    for name,zone in sorted(part.items()):
        if not isinstance(zone,dict) or 'isJoint' not in zone:
            continue
        distances = set(part[m]['antiAirAuraDistance'] for m in zone['guns'])
        if len(distances)!=1:
            raise ValueError('Unexpected 1219756 aura '+name)
        result.append(distances.pop())
    return result


def aura_profiles(part):
    result=[]
    for name,zone in sorted(part.items()):
        if not isinstance(zone,dict) or 'isJoint' not in zone:
            continue
        guns=[part[m] for m in zone['guns']]
        result.append(dict(range=guns[0]['antiAirAuraDistance'],
                           strength=sum(g.get('antiAirAuraStrength',0.) for g in guns),
                           selected=zone.get('selectedTargetCoeff',1.),
                           defensive=bool(zone.get('enableDispersion'))))
    return result


def export(params):
    ships, planes, control, abilities = {}, {}, {}, {}
    catapults, floatplanes, defenses, fires, projectiles, secondaries = {}, {}, {}, {}, {}, {}
    floods, flood_projectiles, visibility, torpedo_visibility = {}, {}, {}, {}
    torpedo_depth = {}
    armor,armor_meshes,shells,bombs,anti_air = {},{},{},{},{}
    fitting_modifiers, concealment_skills = {}, {}
    for obj in params.values():
        info = obj.get('typeinfo', {})
        kind = info.get('type')
        if kind in ('Modernization', 'Exterior', 'Ensign'):
            modifiers = {name:obj[name] for name in FITTING_FIELDS if obj.get(name,1.) != 1.}
            if modifiers:
                fitting_modifiers[str(obj['id'])] = modifiers
        elif kind == 'Crew':
            for skill in obj.get('Skills', {}).values():
                if isinstance(skill,dict) and skill.get('skillType') == 12:
                    concealment_skills[str(obj['id'])] = dict(
                        AirCarrier=skill['aircraftCarrierCoefficient'], Battleship=skill['battleshipCoefficient'],
                        Cruiser=skill['cruiserCoefficient'], Destroyer=skill['destroyerCoefficient'],
                        Submarine=skill['submarineCoefficient'], turnOffOnRetraining=skill['turnOffOnRetraining'])
        if info.get('type')=='Projectile' and obj.get('ammoType') in ('AP','HE'):
            ammunition = bombs if info.get('species')=='Bomb' else shells
            ammunition[str(obj['id'])] = {k:obj[k] for k in (
                'ammoType','alphaDamage','alphaPiercingHE','bulletDiametr','bulletMass',
                'bulletSpeed','bulletAirDrag','bulletKrupp','bulletRicochetAt',
                'bulletAlwaysRicochetAt','bulletCapNormalizeMaxAngle','bulletDetonator',
                'bulletDetonatorThreshold') if k in obj}
        if info.get('type') == 'Projectile' and obj.get('burnProb',0.) > 0.:
            projectiles[str(obj['id'])] = obj['burnProb']
        if info.get('type') == 'Projectile' and obj.get('uwCritical',0.) > 0.:
            flood_projectiles[str(obj['id'])] = obj['uwCritical']
        if info.get('type')=='Projectile' and info.get('species')=='Torpedo':
            torpedo_visibility[str(obj['id'])] = obj.get('visibilityFactor',1.)
            torpedo_depth[str(obj['id'])] = obj['depth']
        if info.get('type')=='Aircraft' and obj.get('isConsumablePlane'):
            floatplanes[str(obj['id'])] = dict(kind=info['species'],height=obj['flightHeight'],
                visionShip=obj.get('visionToShip',0.),
                visionPlane=obj.get('visionToPlane',0.),
                detectShip=obj.get('maxVisibilityFactor',0.),
                detectPlane=obj.get('maxVisibilityFactorByPlane',0.),
                vitality=obj.get('vitalityTime',0.),
                radius=obj['flightRadius'],spin=obj['speedSpinAround'],move=obj['speedMove'],
                ammo=obj.get('aaAmmoAmount',0.),spacing=obj['launchDelayTime'],
                duration=obj['launchPrepareTime']+obj['launchMeetingTime'])
        if info.get('type') == 'Aircraft' and info.get('species') in ('Dive', 'Bomber', 'Fighter'):
            item = params.get(obj.get('bombName'), {})
            def variants(suffix,default):
                field = 'bombing'+suffix
                base = obj.get(field,default)
                ground = obj.get(field+'Ground')
                return [base,base if ground is None else ground]
            planes[str(obj['id'])] = dict(item=item.get('id', 0), ammo=obj.get('aaAmmoAmount', 0.),
                delay=obj.get('bombFallingTime', .3), manual=obj.get('bombFallingTimeGround'),
                speed=item.get('speed', 0.), arming=item.get('armingTime', 0.),
                range=item.get('maxDist', 0.), fuel=obj.get('fuelTime',180.),
                service=obj.get('prepareTime',1.), penalty=obj.get('deathPenalty',1.),
                exitPenalty=obj.get('outOfAttackPlanePenalty',0),
                move=obj.get('speedMove',150.), loaded=obj.get('speedMoveWithBomb',140.),
                landingSpeed=obj.get('speedLanding',0.),
                attack=obj.get('speedAttack',140.), escort=obj.get('speedEscort',145.),
                entry=variants('StartPointDistance',40.), height=variants('AttackPointHeight',10.),
                releaseTime=variants('DropPointTime',.7), interval=variants('Delay',.01),
                exitHeight=variants('RunAwayHeight',15.), exitDistance=variants('RunAwayDistance',20.),
                strafeSpeed=obj.get('stormingSpeed',150.), strafeTime=obj.get('stormingTime',4.),
                strafeCost=obj.get('stormingAmmoSpendCoeff',4.), area=obj.get('stormingArea',[40.,40.,50.]),
                strafeAura=obj.get('stormingAuraCoeff',0.), aura=obj.get('activeAntiAirAura',0.),
                vitalityAir=obj.get('vitalityTimeAir',0.),
                vitality=obj.get('vitalityTime',0.),
                visionShip=obj.get('visionToShip',0.),
                visionPlane=obj.get('visionToPlane',0.),
                detectShip=obj.get('maxVisibilityFactor',0.),
                detectPlane=obj.get('maxVisibilityFactorByPlane',0.),
                drop=obj.get('bombingAttackPointDistance',30.),
                aimedDrop=obj.get('bombingAttackPointDistanceGround'))
            plane = planes[str(obj['id'])]
            if info['species']=='Dive':
                # 1219756 AttackRadiusDrawer scales the displayed ellipse
                # separately for attacks on a ship and a point.
                outer = item['outterSalvoSize']
                inner = item.get('innerSalvoSize')
                if inner and all(outer):
                    plane['innerRatio'] = [float(x)/y for x,y in zip(inner,outer)]
                    plane['innerFraction'] = item.get('innerBombsPercentage',0.)/100.
                plane['ellipse'] = [[size*coef for size,coef in zip(outer,obj[field])]
                                    for field in ('bombSalvoCoef','bombSalvoCoefGround')]
                plane['disruptedEllipse'] = [[size*coef for size,coef in zip(outer,obj[field])]
                                    for field in ('bombSalvoCoefDefense','bombSalvoCoefGroundDefense')]
            elif info['species']=='Bomber':
                # ShipParams.getTorpedoDamage, also used by the port for aircraft.
                plane.update(damage=int(round(item['alphaDamage']/3.+item['damage'])),
                             torpedoAlpha=item['alphaDamage'],torpedoSplash=item['damage'],
                             spread=[obj['torpedoSpreading'],obj['torpedoSpreadingGround']],
                             disruptedSpread=[obj['torpedoSpreadingDefense'],obj['torpedoSpreadingGroundDefense']],
                             aimDistance=obj['torpedoAimDist'], depth=item['depth'],
                             defenseSpeed=obj.get('speedDefense',obj['speedAttack']),
                             formation=obj['formationAttack'][0][0])
                if item.get('ignoreClasses'):
                    plane['ignoreClasses'] = list(item['ignoreClasses'])
                # PGPT704 retains its physical depth. Both preparation and
                # trail records in 1219756 use the standard aircraft depth.
                if item.get('isDeepWater') and item.get('index')=='PGPT704':
                    plane['trailDepth'] = .14
        if info.get('type') != 'Ship':
            continue
        active = {}
        for slot in obj.get('ShipAbilities', {}).values():
            for ref, variant in slot['abils']:
                ability = params[ref]
                stats = ability[variant]
                if stats['consumableType'] in ('crashCrew','regenCrew','speedBoosters',
                        'airDefenseDisp','artilleryBoosters','torpedoReloader','scout','fighter','sonar','rls',
                        'smokeGenerator'):
                    active[str(ability['id'])] = {k:stats[k] for k in (
                        'consumableType','numConsumables','workTime','reloadTime','boostCoeff',
                        'auraCoeff','regenerationHPSpeed','torpedoReloadTime','artilleryDistCoeff',
                        'distShip','distTorpedo','radius','height','startDelayTime','activationDelay',
                        'lifeTime','spawnPointEffect','livePointEffect')
                        if k in stats}
                    if 'planeType' in stats:
                        active[str(ability['id'])]['plane'] = params[stats['planeType']]['id']
        if active:
            abilities[str(obj['id'])] = active
        data = {}
        parts = obj['ShipUpgradeInfo']
        hulls = [(str(params[k]['id']), row['components']) for k, row in parts.items()
                 if isinstance(row, dict) and row.get('ucType') == '_Hull' and 'components' in row]
        for hull,components in hulls:
            hull_part = obj[components['hull'][0]]
            model = hull_part.get('model')
            if model and hull_part.get('armor'):
                mesh = hashlib.sha256(model.encode('utf-8')).hexdigest()
                armor_meshes[mesh] = model
                armor.setdefault(str(obj['id']),{})[hull] = dict(
                    mesh=mesh,plates=hull_part['armor'],species=info['species'],ref=components['hull'][0])
            visibility.setdefault(str(obj['id']),{})[hull] = dict(
                ship=hull_part['visibilityFactor'],plane=hull_part['visibilityFactorByPlane'],
                fireShip=hull_part['visibilityCoefFire'],firePlane=hull_part['visibilityCoefFireByPlane'],
                gunPlane=hull_part['visibilityCoefGKByPlane'],smoke=hull_part['visibilityFactorInSmoke'],
                gunSmoke=hull_part['visibilityCoefGKInSmoke'])
            floods.setdefault(str(obj['id']),{})[hull] = hull_part.get('floodParams',[0.,0.,0.])
            nodes = hull_part.get('burnNodes',[])
            fires.setdefault(str(obj['id']),{})[hull] = [
                [node[1],node[2]/100.,node[3]] for node in nodes]
            guns = []
            for ref in components.get('atba',[]):
                part = obj[ref]
                for name,mount in sorted(part.items()):
                    if not isinstance(mount,dict) or not mount.get('ammoList'):
                        continue
                    ammo = params[mount['ammoList'][0]]
                    guns.append(dict(count=1,barrels=int(mount['numBarrels']),delay=mount['shotDelay'],
                        distance=part['maxDist']/30.,ammoTypes=[ammo['ammoType']],
                        dispersion=[spread_params(part,mount)],
                        ammo=[[ammo['id'],ammo['bulletSpeed'],0,0]],power=int(ammo['alphaDamage']/3.)))
            secondaries.setdefault(str(obj['id']),{})[hull] = guns
            zones = [d for field in ('atba','airDefense') for ref in components.get(field,[])
                     for d in aura_ranges(obj[ref])]
            defenses.setdefault(str(obj['id']),{})[hull] = zones
            anti_air.setdefault(str(obj['id']),{})[hull] = [a for field in ('atba','airDefense')
                       for ref in components.get(field,[]) for a in aura_profiles(obj[ref])]
            for key in components.get('airArmament',[]):
                arm = obj[key]
                if arm.get('launchpadType')=='catapult' and any(k.startswith('HP_') for k in arm):
                    catapults.setdefault(str(obj['id']),{})[hull] = arm['launchPrepareTime']
        for key, row in parts.items():
            if isinstance(row, dict) and row.get('ucType') == '_FlightControl':
                for ref in row.get('components',{}).get('flightControl',[]):
                    control[str(params[key]['id'])] = dict(
                        service=obj[ref].get('prepareTimeFactor',1.),
                        manual=obj[ref].get('isGroundAttackEnabled',False))
            if not isinstance(row, dict) or row.get('ucType') not in ('_Artillery', '_Torpedoes'):
                continue
            field = 'artillery' if row['ucType'] == '_Artillery' else 'torpedoes'
            options = row.get('components', {}).get(field, [])
            for hull, components in hulls:
                refs = [n for n in options if n in components.get(field, [])]
                if not refs:
                    continue
                part = obj[refs[0]]
                mounts = [v for n, v in sorted(part.items())
                          if isinstance(v, dict) and v.get('ammoList')]
                if not mounts:
                    continue
                first = mounts[0]
                items = [params[name] for name in first['ammoList']]
                ammo = [[a['id'], a.get('bulletSpeed') or a.get('speed', 0), a.get('maxDist', 0),
                         a.get('armingTime', 0)] for a in items]
                mount = dict(
                    count=len(mounts), barrels=int(first['numBarrels']), delay=first['shotDelay'],
                    ammoTypes=[a.get('ammoType') for a in items],
                    distance=part.get('maxDist', 0) / 30., ammo=ammo)
                if field=='artillery':
                    mount['dispersion'] = [spread_params(part,gun) for gun in mounts]
                    mount['fireControl'] = fire_control(obj,params)
                    mount['mountBarrels'] = [int(gun['numBarrels']) for gun in mounts]
                    zones = aura_ranges(part)
                    if zones:
                        mount['auras'] = zones
                        mount['aa'] = aura_profiles(part)
                else:
                    mount['launchers'] = []
                    for gun in mounts:
                        item = params[gun['ammoList'][0]]
                        # ShipParams.getTorpedoDamage in build 1219756.
                        damage = int(round(item['alphaDamage']/3.+item['damage']))
                        mount['launchers'].append(dict(sector=gun['horizSector'],closed=gun['deadZone'],
                            yawSpeed=gun['rotationSpeed'][0],arcs=gun['torpedoAngles'],delay=gun['shotDelay'],
                            barrels=int(gun['numBarrels']),ammo=dict(id=item['id'],speed=item['speed'],
                            range=item['maxDist'],arming=item['armingTime'],damage=damage)))
                data.setdefault(hull, {})[str(params[key]['id'])] = mount
        if data:
            ships[str(obj['id'])] = data
    if len(ships) < 300 or '4288511696' not in planes:
        raise ValueError('Expected 1219756 GameParams')
    return dict(ships=ships, planes=planes, control=control, abilities=abilities,
                catapults=catapults, floatplanes=floatplanes, defenses=defenses,
                fires=fires, projectiles=projectiles, secondaries=secondaries,
                floods=floods, floodProjectiles=flood_projectiles,visibility=visibility,
                torpedoVisibility=torpedo_visibility,torpedoDepth=torpedo_depth,
                weatherRules=params['PCOW003_Cloudy']['logic'],armor=armor,armorMeshes=armor_meshes,
                shells=shells,bombs=bombs,
                antiAir=anti_air,fittingModifiers=fitting_modifiers,concealmentSkills=concealment_skills)


if __name__ == '__main__':
    source = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, 'inputs', 'research', 'rts-0712-params.full.json')
    with open(source, 'rb') as stream:
        catalog = export(json.load(stream))
    target = os.path.join(ROOT, 'server', 'data', 'arena_battle.json')
    with open(target, 'wb') as stream:
        stream.write(json.dumps(catalog, sort_keys=True, separators=(',', ':')).encode('ascii'))
    print('Ocean catalog', len(catalog['ships']), 'ships,', len(catalog['planes']), 'aircraft')
