# coding: utf-8
"""Optional looks for the offline client. Everything lands in its res_mods folder.

    python client_extras.py heading <install> [--remove]
        A second, turning ship icon beside every ship marker shows where that ship is
        heading, as seen from the camera: pointing up means it sails away from you.
    python client_extras.py prinz-eugen <install> --source <current World of Warships folder>
    python client_extras.py prinz-eugen <install> --remove
        Prinz Eugen's colour, gloss and occlusion textures from a newer client on this PC.
        Both clients unwrap that hull the same way. The newer client is only read.

Works with the bundled Python 2.7 and with Python 3. No game file is part of this repository.
"""
from __future__ import print_function, unicode_literals
import argparse
import glob
import io
import os
import struct
import zlib

HUD = 'gui/unbound/main_hud_pc.xml'
MARKERS = 'gui/unbound/markers.xml'   # the layout of another edition, not loaded on a PC
EUGEN = 'content/gameplay/germany/ship/cruiser/textures/GSC013_Prinz_Eugen_1945_'
EUGEN_PARTS = ('a.dds', 'a.dd0', 'a.dd1', 'a.dd2', 'mg.dds', 'mg.dd0', 'mg.dd1', 'mg.dd2', 'ao.dds', 'ao.dd0')

# The 1219756 client only runs layout expressions that were compiled into it.
# Every expression below also occurs in the original layouts, character for character.
# The turning ship icon is lifted from MARKERS in the player's own client. It needs a
# ship class, so areas, planes and torpedoes get none.
CLASSES = '''	<block className="SimpleMarker">
		<style>
			<position value="absolute"/>
		</style>
		<bind name="dataRefDH" value="'entity'; '$dataRef.ref'"/>
		<bind name="firstEntityDH" value="'timerEntity'; CC.timer"/>
		<bind name="firstEntityDH" value="'cameraEntity'; CC.camera"/>
		<bind name="perFrameUpdate" value="{x : entity.screenPosition.position.x, y: entity.screenPosition.position.y}"/>
		<bind name="stageSize"/>
		<bind name="ubScaleX" value="1/uiScale"/>
		<bind name="ubScaleY" value="1/uiScale"/>
		<bind name="watchDH" value="'isAlive'; ['entity.health.evKilled']; entity.health.isAlive"/>
		<bind name="watch" value="'isSelf'; entity.relation.value == 0"/>
		<bind name="watchDH" value="'cameraYaw'; ['timerEntity.timer.evFrequent']; math.radToGrad(cameraEntity.camera.yaw)"/>
		<bind name="visible" value="isAlive"/>
		<block>
			<style>
				<position value="absolute"/>
				<left value="-36px"/>
				<top value="-22px"/>
			</style>
			<bind name="rotation" value="-cameraYaw"/>
			ICON_CALL
		</block>
	</block>
	ICON_CLASS
'''
ROOT = '''	<block className="MainHUDPCContainer">
'''
PLACE = '''			<bind name="instance" value="'CombatLogPanel'; {}"/>
'''
ARROWS = '''			<block>
				<styleClass value="$FullsizeAbsolute"/>
				<bind name="collectionRepeatDH" value="CC.screenPosition; 'SimpleMarker'; 'cameraDistanceSortedDescending'; {}"/>
			</block>
'''


def read_packages(index_dir, package_dir, wanted):
    """The wanted files, by name, from a client's .idx and .pkg pairs."""
    found = {}
    for path in glob.glob(os.path.join(index_dir, '*.idx')):
        with open(path, 'rb') as stream:
            data = stream.read()
        names, count, volumes, _, name_at, file_at, volume_at = struct.unpack_from(str('<4I3Q'), data, 16)
        packages, table = {}, {}
        for i in range(volumes):
            at = 16 + volume_at + 24 * i
            size, offset, key = struct.unpack_from(str('<3Q'), data, at)
            packages[key] = data[at + offset:at + offset + size - 1].decode('utf-8')
        for i in range(names):
            at = 16 + name_at + 32 * i
            size, offset, key, parent = struct.unpack_from(str('<4Q'), data, at)
            table[key] = data[at + offset:at + offset + size - 1].decode('utf-8'), parent
        for i in range(count):
            key, volume, offset, packed, _, size, _, _ = struct.unpack_from(
                str('<3Q4IQ'), data, 16 + file_at + 48 * i)
            name, parent = table[key]
            if name not in wanted:
                continue
            while parent in table:
                folder, parent = table[parent]
                name = folder + '/' + name
            if name in wanted.values():
                with open(os.path.join(package_dir, os.path.basename(packages[volume])), 'rb') as stream:
                    stream.seek(offset)
                    body = stream.read(size)
                found[name] = zlib.decompress(body, -15) if packed == 5 else body
    missing = sorted(set(wanted.values()) - set(found))
    if missing:
        raise SystemExit('Not in this client: ' + ', '.join(missing))
    return found


def files(names):
    return dict((name.rsplit('/', 1)[1], name) for name in names)


def cut(text, start, end, after=''):
    begin = text.index(start, text.index(after))
    return text[begin:text.index(end, begin) + len(end)]


def heading(client):
    originals = read_packages(os.path.join(client, 'bin/1219756/idx'), os.path.join(client, 'res_packages'),
                              files((HUD, MARKERS)))
    text, markers = (originals[name].decode('utf-8').replace('\r\n', '\n') for name in (HUD, MARKERS))
    if text.count(ROOT) != 1 or text.count(PLACE) != 1 or 'className="SimpleMarker"' in text:
        raise SystemExit('Unexpected layout: ' + HUD)
    call = cut(markers, '<bind name="instance" value="\'ShipMarkerIconCentered\'', '/>',
               after='<block className="ShipMarkerContentTactical">')
    icon = cut(markers, '<block className="ShipMarkerIconCentered">', '\n\t</block>')
    lock = cut(icon, '\n\t\t<block>', '\n\t\t</block>')
    if '_rotate: true' not in call or 'AimTargetLock' not in lock:
        raise SystemExit('Unexpected layout: ' + MARKERS)
    classes = CLASSES.replace('ICON_CALL', call).replace('ICON_CLASS', icon.replace(lock, ''))
    text = text.replace(ROOT, classes + ROOT).replace(PLACE, ARROWS + PLACE)
    return {HUD: text.encode('utf-8')}


def prinz_eugen(source):
    builds = [name for name in os.listdir(os.path.join(source, 'bin')) if name.isdigit()]
    index = os.path.join(source, 'bin', max(builds, key=int), 'idx')
    result = read_packages(index, os.path.join(source, 'res_packages'), files([EUGEN + part for part in EUGEN_PARTS]))
    if any(body[84:88] != b'DXT1' for body in result.values()):
        raise SystemExit('This client uses a texture format that 0.7.12 cannot read.')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('extra', choices=('heading', 'prinz-eugen'))
    parser.add_argument('install')
    parser.add_argument('--source')
    parser.add_argument('--remove', action='store_true')
    args = parser.parse_args()
    client = os.path.join(args.install, 'server', 'client')
    overlay = os.path.join(client, 'bin', '1219756', 'res_mods', '0.7.12.0')
    if not os.path.isfile(os.path.join(args.install, '.offline-0712')):
        raise SystemExit('Not an offline 0.7.12 install: ' + args.install)
    names = (HUD,) if args.extra == 'heading' else [EUGEN + part for part in EUGEN_PARTS]
    if args.remove:
        for name in names:
            path = os.path.join(overlay, name)
            if os.path.isfile(path):
                os.remove(path)
        print('removed ' + args.extra)
        return
    if args.extra == 'prinz-eugen' and not args.source:
        parser.error('--source is needed')
    new = heading(client) if args.extra == 'heading' else prinz_eugen(args.source)
    for name, body in sorted(new.items()):
        path = os.path.join(overlay, name)
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        with io.open(path, 'wb') as out:
            out.write(body)
        print('%s %d bytes' % (name, len(body)))


if __name__ == '__main__':
    main()
