# coding: utf-8
"""Own every playable ship, with all modules researched and the top ones fitted.

Run with the bundled Python 2.7:  python unlock_all.py <install>\\server [save.sqlite3]
The save is backed up next to itself first.
"""
from __future__ import print_function
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import time

# 'unavailable', 'disabled' and 'demoWithoutStats' are placeholders, not ships to own.
# 'clan' ships are rental copies such as [Yamato] and 'preserved' ships are retired
# "(old)" versions. Owning them shows the same ship twice in the port.
PLAYABLE = ('start', 'upgradeable', 'upgradeableExclusive', 'special', 'specialUnsellable')


def main(server, db_path=None):
    sys.path.insert(0, server)
    import port_ships
    import port_store
    db_path = db_path or port_store.DB
    if db_path == port_store.DB:
        tasks = subprocess.check_output(['tasklist', '/NH']).lower()
        if 'worldofwarships' in tasks or 'wws-local-server' in tasks:
            sys.exit('Close the offline game first.')
    backup = '%s.%s.before-unlock-all.bak' % (db_path, time.strftime('%Y%m%d-%H%M%S'))
    shutil.copy2(db_path, backup)
    db = sqlite3.connect(db_path)
    try:
        state = port_store.read(db)
        storage = state['storage']
        added = 0
        for sid, ship in sorted(port_ships.SHIPS.items()):
            old = dict(state['ships']).get(sid)
            if ship['group'] not in PLAYABLE or (old and old[0]):
                continue
            if ship['group'] in ('special', 'specialUnsellable') and ship['permoflages']:
                camo = ship['permoflages'][1 if ship['index'] == 'PJSD708' else 0]
                port_ships.grant_bundle_ship(state, sid, camo)
            else:
                port_ships._replace(state, sid, port_ships._unfitted(True, old[1] if old else 0))
            modules = ship['modules']
            fitted = port_ships._stock(ship)
            depth = lambda mid: len(list(port_ships._chain(modules, mid)))
            for mid in sorted((int(k) for k in modules), key=lambda m: (depth(m), m)):
                storage.setdefault(mid, 0)
                fitted = port_ships._fit(ship, fitted, mid)
            data = dict(state['ships'])[sid]
            packed = struct.pack('<%dI' % len(fitted), *sorted(fitted.values()))
            port_ships._replace(state, sid, (True, data[1], packed, data[3]))
            added += 1
        with db:
            port_store.save(db, state)
        owned = sum(1 for _, d in port_store.read(db)['ships'] if d[0])
        integrity = db.execute('PRAGMA integrity_check').fetchone()[0]
    finally:
        db.close()
    print('added=%s owned=%s integrity=%s' % (added, owned, integrity))
    print('backup: ' + backup)


if __name__ == '__main__':
    main(*sys.argv[1:])
