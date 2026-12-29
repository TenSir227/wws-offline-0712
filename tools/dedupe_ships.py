# coding: utf-8
"""Show every ship once in the port, without touching the technology tree.

Rental copies ('clan', shown as [Yamato]) and retired versions ('preserved', shown as
"(old)") leave the save. Whatever was mounted on a rental copy moves to the real ship.
The old and new carriers are different ships that share one name, and the old ones are
nodes of the in-game tree, so they stay owned and are told apart by name instead.

Run with the bundled Python 2.7:  python dedupe_ships.py <install>\\server [save.sqlite3]
The save and the text catalogue are backed up next to themselves first.
"""
from __future__ import print_function, unicode_literals
import collections
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import time

COPIES = ('clan', 'preserved')
# Two unrelated ships with the same Chinese name. Mutsu was translated as Mutsuki.
SAME_NAME = {'PJSB506': '陆奥', 'PRSD107': '无畏（苏联）', 'PWSD501': '闪电（波兰）'}
NEW_CARRIER = '%s 新版'


def original(ships, sid):
    """The technology tree ship that a rental copy duplicates."""
    name = ships[sid]['name'].split('_', 1)[1]
    return next((key for key, ship in ships.items() if ship['group'] == 'upgradeable' and
                 ship['name'].split('_', 1)[1] == name and ship['level'] == ships[sid]['level']), None)


def unfitted(fittings):
    mods, (camos, flags, more), (abilities, count), rest = fittings
    return not (any(mods) or camos or flags or more or any(abilities) or count or rest)


def remove_copies(state, ships):
    """Drop the copies from the save. Returns the removed ship IDs.

    A copy that holds something the real ship cannot take over stays in the save.
    """
    rows = dict(state['ships'])
    capacity, crews, (assigned, basket) = state['crews']
    assigned = dict(assigned)
    twins = {}
    for sid in sorted(rows):
        if ships[sid]['group'] not in COPIES:
            continue
        twin = original(ships, sid) if ships[sid]['group'] == 'clan' else None
        if twin and (twin in twins.values() or not rows.get(twin, (False,))[0]):
            twin = None
        fitted = not unfitted(rows[sid][3])
        crewed = sid in assigned.values() or any(row[6] == sid for row in crews)
        if twin:
            keep = (fitted and not unfitted(rows[twin][3]) or
                    sid in assigned.values() and twin in assigned.values())
        else:
            keep = fitted or crewed or rows[sid][1]
        if state.get('hold', {}).get(sid) and not (twin and fitted):
            keep = True
        if not keep:
            twins[sid] = twin
    for sid, twin in twins.items():
        if twin:
            _, xp, modules, fittings = rows[twin]
            if not unfitted(rows[sid][3]):
                fittings = rows[sid][3]
                if sid in state.get('hold', {}):
                    state['hold'].setdefault(twin, {}).update(state['hold'].pop(sid))
            rows[twin] = (True, xp + rows[sid][1], modules, fittings)
            crews = [row[:6] + (twin,) + row[7:] if row[6] == sid else row for row in crews]
            assigned = dict((crew, twin if ship == sid else ship) for crew, ship in assigned.items())
        if state['activeShip'] == sid:
            state['activeShip'] = twin or next(key for key, row in state['ships']
                                               if row[0] and key not in twins)
    state['ships'] = [(sid, rows[sid]) for sid, _ in state['ships'] if sid not in twins]
    state['crews'] = (capacity, crews, (assigned, basket))
    return sorted(twins)


def read_mo(path):
    with open(path, 'rb') as source:
        data = source.read()
    count, keys, values = struct.unpack_from(str('<3I'), data, 8)

    def strings(table):
        for index in range(count):
            size, start = struct.unpack_from(str('<2I'), data, table + 8 * index)
            yield data[start:start + size]
    return dict(zip(strings(keys), strings(values)))


def write_mo(path, texts):
    keys = sorted(texts)
    tables, body = ([], []), []
    offset = 28 + 16 * len(keys)
    for table, strings in zip(tables, (keys, [texts[key] for key in keys])):
        for value in strings:
            table.append(struct.pack(str('<2I'), len(value), offset))
            body.append(value + b'\0')
            offset += len(value) + 1
    head = struct.pack(str('<7I'), 0x950412de, 0, len(keys), 28, 28 + 8 * len(keys), 0, 0)
    with open(path + '.tmp', 'wb') as out:
        out.write(head + b''.join(tables[0]) + b''.join(tables[1]) + b''.join(body))
    if os.path.exists(path):
        os.remove(path)
    os.rename(path + '.tmp', path)


def names(ships, added, title):
    """New display names: ship index -> name. Only for carriers with an older namesake."""
    groups = collections.defaultdict(list)
    for sid, ship in ships.items():
        if ship['species'] == 'AirCarrier' and ship['group'] in ('upgradeable', 'special'):
            groups[title(ship['index'])].append(sid)
    result = dict(SAME_NAME)
    for name, group in groups.items():
        if any(str(sid) not in added for sid in group):
            result.update((ships[sid]['index'], NEW_CARRIER % name) for sid in group if str(sid) in added)
    return result


def main(server, db_path=None):
    sys.path.insert(0, server)
    import port_ships
    import port_store
    import port_web
    live = db_path is None
    db_path = db_path or port_store.DB
    if live:
        tasks = subprocess.check_output(['tasklist', '/NH']).lower()
        if b'worldofwarships' in tasks or b'wws-local-server' in tasks:
            sys.exit('Close the offline game first.')
    stamp = time.strftime(str('%Y%m%d-%H%M%S'))
    ships = port_ships.SHIPS
    backup = '%s.%s.before-dedupe-copies.bak' % (db_path, stamp)
    shutil.copy2(db_path, backup)
    db = sqlite3.connect(db_path)
    try:
        state = port_store.read(db)
        removed = remove_copies(state, ships)
        with db:
            port_store.save(db, state)
        owned = [sid for sid, row in port_store.read(db)['ships'] if row[0]]
    finally:
        db.close()
    print('removed=%d owned=%d' % (len(removed), len(owned)))
    print('save backup: ' + backup)
    if not live:
        return
    catalogue = port_web._file
    texts = read_mo(catalogue)

    def title(index):
        return texts.get(('IDS_' + index).encode('ascii'), b'').decode('utf-8')
    changes = names(ships, port_ships.PACKAGE.get('port', {}), title)
    shutil.copy2(catalogue, '%s.%s.before-names.bak' % (catalogue, stamp))
    for index, name in changes.items():
        for suffix in ('', '_FULL'):
            texts[('IDS_' + index + suffix).encode('ascii')] = name.encode('utf-8')
    write_mo(catalogue, texts)
    print('renamed=%d in %s' % (len(changes), catalogue))
    shown = collections.Counter(title(ships[sid]['index']) for sid in owned)
    print('ships sharing a name=%d' % sum(1 for name, n in shown.items() if name and n > 1))


if __name__ == '__main__':
    main(*sys.argv[1:])
