# coding: utf-8
"""End-to-end worker without a game window or fixed service ports.

Unit tests create a fresh dock. Running this file with --ui-copy uses only
a disposable copy of the isolated UI QA save and never opens the daily dock.
"""
from __future__ import print_function
import cStringIO
import errno
import hashlib
import httplib
import json
import os
import Queue
import shutil
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import traceback
import unittest
import zlib

from test_arena_duel import HAKURYU, MUSASHI, MIDWAY, cell, raw
from test_arena_session import MODULES
from test_arena_orders import order
from arena_afterbattle import FIELDS
from arena_air import (ASSIGN_ORDER, ATTACK_SHIP, ATTACK_GROUND, POINT, ESCORT_PLANE, FRIEND_PLANE,
                       PREPARING, READY, LAUNCHING)
from arena_consumables import CONTROL
from arena_effects import PLAYER, BOT, BOMB_ARMOR_RIBBONS
from check_port import check_streams
import native_bootstrap
import native_msgpack
import port_arena
import port_changes
import port_ships
import port_store
import port_tiny
import port_worker
import port_web

COPY_UI = __name__=='__main__' and '--ui-copy' in sys.argv
if COPY_UI:
    sys.argv.remove('--ui-copy')


class FrameDiagnostics(unittest.TestCase):
    def test_collection_thresholds_restored_across_reentry_and_exit(self):
        import gc
        initial = gc.get_threshold()
        self.addCleanup(gc.set_threshold,*initial)
        for i in range(2):
            previous = port_worker.battle_collections(True,None)
            self.assertEqual(previous,initial)
            self.assertGreater(gc.get_threshold()[0],0)
            self.assertGreater(gc.get_threshold()[2],initial[2])
            self.assertEqual(port_worker.battle_collections(True,previous),initial)
            self.assertIsNone(port_worker.battle_collections(False,previous))
            self.assertEqual(gc.get_threshold(),initial)
            self.assertIsNone(port_worker.battle_collections(False,None))

    def test_detailed_qa_contacts_are_one_write_in_original_order(self):
        from test_arena_duel import ArenaCodec,Duel,scene
        d = Duel(ArenaCodec(),*scene(MUSASHI))
        d.clock = 12.345
        d.trace_battle = True
        d.effects.armor_contacts = [dict(owner=BOT,target=PLAYER,slot=i) for i in range(8)]
        writes = []
        old = sys.stdout
        try:
            sys.stdout = type('Writer',(object,),dict(write=staticmethod(writes.append)))()
            d.armor_feedback()
            d.trace_battle = False
            d.armor_feedback()
        finally:
            sys.stdout = old
        self.assertEqual(len(writes),1)
        self.assertEqual(writes[0].splitlines(),['ocean armor %s %s'%(round(d.clock,2),c)
                                                 for c in d.effects.armor_contacts])


class DriverClock(object):
    def __init__(self):
        self.now = time.time()
        self.ready = threading.Event()

    def time(self):
        return self.now

    def sleep(self,seconds):
        self.ready.wait(seconds)
        self.ready.clear()


def digest(path):
    with open(path,'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


@unittest.skipUnless(os.name=='nt','1219756 worker runs on Windows')
class WorkerTest(unittest.TestCase):
    def replace(self,obj,name,value):
        self.addCleanup(setattr,obj,name,getattr(obj,name))
        setattr(obj,name,value)

    def test_temporarily_unreadable_request_remains_at_the_same_sequence(self):
        path = os.path.join(self.ipc,'native-requests','locked.json')
        with open(path,'wb') as stream:
            json.dump(dict(sequence=1),stream)
        actual_read = port_worker.read_json
        def sharing_violation(name):
            raise IOError(errno.EACCES,'transient sharing violation',name)
        self.replace(port_worker,'read_json',sharing_violation)
        try:
            self.assertIsNone(port_worker.read_request(path,0))
            self.assertTrue(os.path.isfile(path))
        finally:
            port_worker.read_json = actual_read
        self.assertEqual(port_worker.read_request(path,0),dict(sequence=1))

    def state(self):
        db = sqlite3.connect(self.database)
        try:
            return port_store.read(db)
        finally:
            db.close()

    def remove_session(self):
        folder = os.path.realpath(self.folder)
        self.assertEqual(os.path.dirname(folder),os.path.realpath(self.root))
        self.assertTrue(os.path.basename(folder).startswith('ocean-worker-test-'))
        for sub in ('live/native-requests','live/native-responses','live','data',''):
            path = os.path.join(folder,sub)
            for name in os.listdir(path):
                os.remove(os.path.join(path,name))
            os.rmdir(path)

    def setUp(self):
        # This driver's scripted timings and two ship IDs describe only the
        # isolated practice arena. Daily queue sizes are tested independently.
        original=os.environ.copy()
        self.addCleanup(lambda:(os.environ.clear(),os.environ.update(original)))
        os.environ['WWS0712_UI_TEST']='1'
        for key in ('WWS0712_FLEET','WWS0712_QA_FLEET','WWS0712_RANDOM_BATTLE','WWS0712_BATTLE_MAP'):
            os.environ.pop(key,None)
        self.root = os.path.join(native_bootstrap.ROOT,'state')
        if not os.path.isdir(self.root):
            os.makedirs(self.root)
        self.folder = tempfile.mkdtemp(dir=self.root,prefix='ocean-worker-test-')
        # Use the maps advertised by this session, not a cached daily
        # login from an earlier launch of the installed service.
        os.mkdir(os.path.join(self.folder,'data'))
        self.maps_path=os.path.join(self.folder,'data','native-bootstrap.json')
        with open(self.maps_path,'wb') as f:
            json.dump(dict(mapKeys=port_arena.dock_map_keys()),f)
        self.replace(port_worker,'ROOT',self.folder)
        self.ipc = os.path.join(self.folder,'live')
        os.mkdir(self.ipc)
        for name in ('native-requests','native-responses'):
            os.mkdir(os.path.join(self.ipc,name))
        self.addCleanup(self.remove_session)
        self.database = os.path.join(self.folder,'worker-test.sqlite3')
        if COPY_UI:
            source = os.path.join(native_bootstrap.ROOT,'saves','qa-0712-ui-test.sqlite3')
            fingerprint = digest(source)
            shutil.copyfile(source,self.database)
            self.assertEqual(fingerprint,digest(self.database))
            self.addCleanup(lambda:self.assertEqual(fingerprint,digest(source)))
        else:
            state = port_store.load_profile(self.database,os.path.join(self.folder,'no-prefs.xml'),qa=True)
            ships = dict(state['ships'])
            row = ships[HAKURYU]
            ships[HAKURYU] = row[:2]+(struct.pack('<6I',*MODULES),row[3])
            ships[MUSASHI] = port_ships._unfitted(True)
            state['ships'] = sorted(ships.items())
            db = sqlite3.connect(self.database)
            try:
                with db:
                    port_store.save(db,state)
            finally:
                db.close()
        self.initial = self.state()
        self.pid = os.getpid()
        self.sequence = 0
        self.clock = DriverClock()
        self.replies = Queue.Queue()
        self.frames = []
        self.streams = []
        self.summary = []
        self.replace(sys,'stdout',cStringIO.StringIO())
        self.replace(sys,'stderr',cStringIO.StringIO())
        self.replace(port_worker,'STATE',self.folder)
        self.replace(port_store,'DB',self.database)
        self.replace(port_store,'select_ship',lambda state:None)
        self.replace(port_arena,'time',self.clock)
        self.replace(port_worker,'time',self.clock)
        original_start = port_web.start
        def serve(notify):
            self.http = original_start(notify,port=0,database=self.database)
            return self.http
        self.replace(port_web,'start',serve)
        publish = port_worker.publish
        publish('ready.json',dict(pid=self.pid,bind='127.0.0.1:20712',
                                  startedUnix=int(time.time())-1,battleWireExperiment=True,
                                  nativeIpcDirectory=self.ipc))
        def send(name,data,directory=None):
            publish(name,data,directory)
            self.replies.put(os.path.join(directory or self.folder,name))
        self.replace(port_worker,'publish',send)
        def run():
            try:
                port_worker.main(self.pid)
            except Exception:
                self.replies.put(Exception(traceback.format_exc()))
        self.worker = threading.Thread(target=run)
        self.worker.daemon = True
        self.worker.start()
        self.addCleanup(self.stop_worker)
        self.assertEqual(self.read()['serverPid'],self.pid)
        self.assertEqual(self.http.server_address[0],'127.0.0.1')
        self.assertEqual(self.http.database,self.database)

    def stop_worker(self):
        with open(os.path.join(self.folder,'stop.flag'),'wb'):
            pass
        self.clock.ready.set()
        self.worker.join(6.)
        self.assertFalse(self.worker.is_alive())
        self.assertEqual(sys.stderr.getvalue(),'')
        if COPY_UI:
            for result in self.summary:
                print(result,file=sys.__stdout__)

    def read(self):
        try:
            name = self.replies.get(timeout=5.)
        except Queue.Empty:
            self.fail('Worker response missing: '+sys.stderr.getvalue()[-500:])
        if isinstance(name,Exception):
            raise name
        item = port_worker.read_json(name)
        self.assertEqual(item['serverPid'],self.pid)
        if 'request' in item:
            self.assertEqual(item['loginNumber'],1)
            self.assertEqual(item['request'],os.path.basename(name))
        for m in item.get('wireMessages',[]):
            if m['id']==28:
                owner,x,y,z,roll,pitch,yaw = struct.unpack('<I6f',raw(m))
                self.assertIn(owner,(PLAYER,BOT))
                self.assertEqual((y,roll,pitch),(0.,0.,0.))
                self.frames.append((owner,x,y,z,yaw))
        self.streams.extend(call for call in item.get('sequence',[]) if 'resourceId' in call)
        return item

    def submit(self,method,data='',entity=1,reply=True):
        self.sequence += 1
        name = '%d-%012d.json'%(self.pid,self.sequence)
        path = os.path.join(self.ipc,'native-requests',name)
        with open(path+'.tmp','wb') as f:
            json.dump(dict(serverPid=self.pid,loginNumber=1,entityType=entity,methodId=method,
                           sequence=self.sequence,payload=data.encode('hex')),f)
        os.rename(path+'.tmp',path)
        self.clock.ready.set()
        if reply:
            output = self.read()
            self.assertEqual(output['request'],name)
            return output

    def tick(self,delta=.25):
        self.clock.now += delta
        self.clock.ready.set()
        return self.read()

    def begin(self,sid):
        self.frames = []
        request = '\2\1'+struct.pack('<qqii',sid,1,0,-1)
        self.assertEqual(self.submit(152,request,3)['sequence'][0]['name'],'onEnqueued')
        self.assertEqual(self.tick(3.)['sequence'][0]['name'],'onPrepareingForBattle')
        self.assertEqual(self.tick(.6)['sequence'][0]['name'],'onGameRoomStateInit')
        self.tick(.75)
        self.submit(146)
        self.submit(15,struct.pack('<I',PLAYER))
        self.submit(19,cell())
        self.assertEqual([f[0] for f in self.frames],[PLAYER,BOT])
        self.tick(port_arena.COUNTDOWN_SECONDS)

    def attack(self,index,command=ATTACK_SHIP):
        data = (order(index,command,FRIEND_PLANE,(4<<32)|PLAYER) if command==ESCORT_PLANE
                else order(index,command))
        response = self.submit(ASSIGN_ORDER,data)
        self.assertEqual([raw(m) for m in response['wireMessages'] if m['id']==93],
                         [struct.pack('<BBB',index,command,1)])

    def finish(self,early=False):
        if early:
            self.assertEqual([m['id'] for m in self.submit(137)['wireMessages']],[26,69])
        else:
            self.tick(6.)
        self.tick(.75)
        dock = self.submit(187,'',3)['sequence']
        self.assertEqual(dock[0]['name'],'receiveActiveShip')
        self.assertEqual(dock[-1]['name'],'onAccountReallyCreated')
        self.assertFalse(any(call.get('resourceId')==0x102 for call in dock))
        report = self.state()['arenaHistory'][0]
        self.summary.append((report['sid'],report['outcome'],len(self.frames),report['damage'],
                             report['bombHits'],report['torpedoHits'],report['credits']))
        if early:
            self.assertEqual((report['outcome'],report['credits'],report['xp']),('left',0,0))
            return
        records = self.tick(1.25)['sequence']
        self.assertEqual([call['resourceId'] for call in records],[0x102])
        _,uid,_,_,_,players,_ = native_msgpack.loads(zlib.decompress(records[0]['data'].decode('hex')))
        self.assertEqual(uid,report['id'])
        data = dict(zip(FIELDS['player'],players[1]))
        self.assertEqual(report['outcome'],'win')
        self.assertEqual(report['airDamage'],data['damage_bomb']+data['damage_tbomb'])
        self.assertEqual(report['bombHits'],data['hits_bomb'])
        self.assertEqual(report['torpedoHits'],data['hits_tbomb'])
        self.assertEqual(report['mainHits'],data['hits_main_he']+data['hits_main_ap'])
        if report['sid']==MUSASHI:
            self.assertEqual(data['hits_main_he'],0)
            self.assertGreater(data['damage_main_ap'],0)
        self.assertEqual(report['xp'],data['exp'])
        self.assertEqual(report['damage'],report['airDamage']+data['damage_main_he']+data['damage_main_ap']+data['damage_fire']+
                         data['damage_atba_he']+data['damage_atba_ap']+data['damage_flood'])
        self.assertGreater(report['credits'],0)
        return report

    def trade_once(self,op,duplicate=False):
        # Every new Account can legitimately issue transaction 1.
        raw = struct.pack('<I',1)+port_changes.blob(port_tiny.dumps([dict(op=op)]))+'\0'*4
        seq = self.submit(192,raw,3)['sequence']
        self.assertEqual([c['name'] for c in seq],
                         ([] if duplicate else ['receiveChanges'])+['receiveTransactionState'])
        reply = seq[-1]['data'].decode('hex')
        self.assertEqual(reply[:4],raw[:4])
        self.assertEqual(port_tiny.loads(port_worker.unblob(reply[4:])),{})

    def test_returned_account_reuses_tx_after_different_and_identical_purchases(self):
        initial = self.state()
        self.trade_once('IncreaseBarracksCapacity')
        self.trade_once('IncreaseBarracksCapacity',duplicate=True)
        self.begin(HAKURYU)
        self.finish(early=True)
        self.trade_once('BuySlot')
        self.submit(187,'',3,reply=False)
        self.trade_once('BuySlot',duplicate=True)
        self.begin(HAKURYU)
        self.finish(early=True)
        self.trade_once('BuySlot')
        self.trade_once('BuySlot',duplicate=True)
        final = self.state()
        self.assertEqual(final['crews'][0],initial['crews'][0]+4)
        self.assertEqual(final['slots'],initial['slots']+2)
        self.assertEqual(final['wallet']['gold'],initial['wallet']['gold']-700)

    def test_worker_cancels_a_different_login_map_list_before_matchmaking(self):
        self.assertEqual(port_arena.dock_map_keys(),[port_arena.OCEAN_MAP])
        with open(self.maps_path,'wb') as f:
            json.dump(dict(mapKeys=[port_arena.OCEAN_MAP,'01_solomon_islands']),f)
        request='\2\1'+struct.pack('<qqii',HAKURYU,1,0,-1)
        seq=self.submit(152,request,3)['sequence']
        self.assertEqual(seq[0]['name'],'onDequeued')
        self.assertNotIn('onEnqueued',[s.get('name') for s in seq])
        self.assertEqual(self.state().get('arenaHistory'),self.initial.get('arenaHistory'))

    def test_cancel_does_not_rotate_receipts_and_dock_timeout_rotates_only_once(self):
        self.trade_once('BuySlot')
        request = '\2\1'+struct.pack('<qqii',HAKURYU,1,0,-1)
        self.assertEqual(self.submit(152,request,3)['sequence'][0]['name'],'onEnqueued')
        self.assertEqual(self.submit(143,'\2\2',3)['sequence'][0]['name'],'onDequeued')
        self.trade_once('BuySlot',duplicate=True)
        self.begin(HAKURYU)
        self.submit(137)
        self.tick(.75)
        self.assertEqual(self.tick(port_arena.ACCOUNT_LOAD_TIMEOUT+.01)['sequence'][-1]['name'],
                         'onAccountReallyCreated')
        self.trade_once('BuySlot')
        self.submit(187,'',3,reply=False)
        self.trade_once('BuySlot',duplicate=True)
        self.assertEqual(self.state()['slots'],self.initial['slots']+2)
        self.assertEqual(self.state()['wallet']['gold'],self.initial['wallet']['gold']-600)

    def test_client_command_runs_between_continuously_due_battle_ticks(self):
        self.begin(MUSASHI)
        in_tick,release_tick = threading.Event(),threading.Event()
        tick_until = port_arena.Arena.tick
        def busy_tick(arena):
            if arena.phase!='running':
                return tick_until(arena)
            in_tick.set()
            release_tick.wait(1.)
            return dict(wireMessages=[port_arena.select()],transient=True)
        self.replace(port_arena.Arena,'tick',busy_tick)
        self.clock.ready.set()
        self.assertTrue(in_tick.wait(2.))
        self.submit(137,reply=False)
        release_tick.set()
        self.assertTrue(self.read()['transient'])
        response = self.read()
        self.assertEqual(response['request'],'%d-%012d.json'%(self.pid,self.sequence))
        self.assertEqual([packet['id'] for packet in response['wireMessages']],[26,69])

    def test_port_sorties_results_campaign_and_repeat_matches(self):
        # All commands pass through port_worker, with a separate HTTP port.
        original_duel = port_arena.Duel
        def repeatable(*args,**kwargs):
            duel = original_duel(*args,**kwargs)
            # Both fleets' independently dispersed volleys affect the end
            # time. Keep this fixture deterministic across repeated runs.
            duel.effects.dispersion_rng.seed(1234)
            duel.air.pattern_rng.seed(712)
            duel.air.combat_rng.seed(712)
            self.active_duel = duel
            return duel
        self.replace(port_arena,'Duel',repeatable)
        tid = 4286988208
        self.submit(148,struct.pack('<BBq',18,2,tid),3)
        self.begin(HAKURYU)
        # Close at half speed so returning strikes spend less time in transit.
        self.submit(34,cell('f',.5),reply=False)
        self.attack(3)
        self.attack(0,ESCORT_PLANE)
        for i in (4,5,6,7):
            self.attack(i)
        def confirmed(messages):
            for m in messages:
                if m['id']==113:
                    plane = struct.unpack_from('<q',raw(m))[0]
                    if plane&0xffffffff==PLAYER:
                        yield (plane>>32)-1
        released = []
        departed,available = [],set()
        for step in xrange(1600):
            # Use the client's actual deck feedback. A plane still in the
            # landing queue cannot accept a new strike at a fixed deadline.
            if step%8==0:
                for index in sorted(available):
                    self.attack(index)
                available.clear()
            d = self.active_duel
            if d.air.deck_closed and d.consumables.ready.get(CONTROL,0.)<=d.clock:
                self.submit(21,cell('b',CONTROL))
            messages = self.tick()['wireMessages']
            for m in messages:
                if m['id']==84:
                    index,state = struct.unpack('<BB',raw(m))
                    if state==LAUNCHING:
                        departed.append(index)
                    if index>=3 and state in (PREPARING,READY):
                        available.add(index)
            released.extend(confirmed(messages))
            if any(m['id']==82 and len(raw(m))==2 for m in messages):
                break
        else:
            self.fail('Carrier battle did not finish')
        self.assertTrue(set((3,4,5,6,7)).issubset(released))
        self.assertTrue(set((0,3,4,5,6,7)).issubset(departed))
        first = self.finish()
        self.assertGreater(first['bombHits'],0)
        self.assertGreater(first['torpedoHits'],0)
        self.assertGreater(first['planesDown'],0)
        self.assertEqual(first['damage'],first['airDamage']+first['fireDamage']+first['secondaryDamage']+first['floodDamage'])
        # This exercises the full request/result loop. Use a repeatable
        # grouping and lead the moving target using the received frames.
        def surface(*args,**kwargs):
            duel = repeatable(*args,**kwargs)
            duel.effects.main_dispersion[PLAYER] = 0.
            return duel
        self.replace(port_arena,'Duel',surface)
        self.begin(MUSASHI)
        # The grouped waterline shots meet Buffalo's belt. HE cannot pierce
        # it. Select AP before the first full-length load runs out.
        self.submit(32,cell('I',1))
        self.submit(34,cell('f',.5),reply=False)
        self.submit(35,cell('f',-.65),reply=False)
        for step in xrange(960):
            if step and step%122==0:
                bot_frames = [f for f in self.frames if f[0]==BOT]
                _,x,y,z,_ = bot_frames[-1]
                if len(bot_frames)>4:
                    _,px,_,pz,_ = bot_frames[-5]
                    x,z = x+(x-px)*3.,z+(z-pz)*3.
                self.submit(43,cell('3fB',x,y,z,0),reply=False)
                # Leave two 250 ms frames of slack after the native 30 s reload.
                self.submit(15,cell())
            if any(m['id']==82 and len(raw(m))==2 for m in self.tick()['wireMessages']):
                break
        else:
            self.fail('Surface battle did not finish')
        self.assertGreater(len(set(f[-1] for f in self.frames if f[0]==PLAYER)),10)
        second = self.finish()
        self.assertEqual(second['airDamage'],0)
        self.assertGreater(second['mainHits'],0)
        def stationary(*args,**kwargs):
            duel = repeatable(*args,**kwargs)
            duel._steer_bot = lambda:None
            duel.air.patrol_at = duel.next_bot = 999.
            return duel
        self.replace(port_arena,'Duel',stationary)
        self.begin(MIDWAY)
        for i in (4,5):
            # Aim the actual manual pattern down the hull. A disrupted
            # automatic pattern can miss the entire deck.
            reply = self.submit(ASSIGN_ORDER,order(i,ATTACK_GROUND,POINT,0,-30.,-15.,0))
            self.assertEqual([raw(m) for m in reply['wireMessages'] if m['id']==93],
                             [struct.pack('<BBB',i,ATTACK_GROUND,1)])
        manual,bomb_ribbons = [],[]
        ribbon_ids = set(r[0] for r in BOMB_ARMOR_RIBBONS.values())
        for step in xrange(400):
            messages = self.tick()['wireMessages']
            manual.extend(confirmed(messages))
            bomb_ribbons.extend(ord(raw(m)) for m in messages
                                if m['id']==79 and ord(raw(m)) in ribbon_ids)
            if len(manual)==2:
                break
        self.assertEqual(manual,[4,5])
        for _ in xrange(20):
            bomb_ribbons.extend(ord(raw(m)) for m in self.tick()['wireMessages']
                                if m['id']==79 and ord(raw(m)) in ribbon_ids)
        self.finish(early=True)
        state = self.state()
        self.assertEqual(state['arenaHistory'][1:3],[second,first])
        self.assertEqual(state['wallet']['credits']-self.initial['wallet']['credits'],
                         first['credits']+second['credits'])
        self.assertEqual(state['campaigns']['taskProgress'][tid],2)
        self.assertEqual(state['arenaHistory'][0]['sid'],MIDWAY)
        self.assertEqual(state['arenaHistory'][0]['sorties'],2)
        self.assertEqual(len(bomb_ribbons),3)
        self.assertEqual(state['arenaHistory'][0]['bombHits'],len(bomb_ribbons))
        self.assertEqual([v['resourceId'] for v in self.streams],[0x1201,0x102]*2)
        conn = httplib.HTTPConnection('127.0.0.1',self.http.server_port,timeout=5.)
        try:
            conn.request('GET','/results')
            response = conn.getresponse()
            self.assertEqual(response.status,200)
            html = response.read().decode('utf-8')
        finally:
            conn.close()
        self.assertIn(u'舰载机伤害 <b>{:,}</b>'.format(first['airDamage']),html)
        self.assertIn(u'主炮命中 <b>{:,}</b>'.format(second['mainHits']),html)
        self.assertIn(u'提前离开',html)
        # Synthetic acks exercise check_port's comparison with changing data.
        initial = native_bootstrap.initial_streams(self.initial)
        initial.append(native_bootstrap.stream('receiveState',
                       {k:self.initial[k] for k in native_bootstrap.DOCK_FIELDS}))
        acks = []
        for stream in initial+self.streams:
            payload = stream['data'].decode('hex')
            n,crc = len(payload),zlib.crc32(payload)&0xffffffff
            body = struct.pack('<HBIIII',stream['resourceId'],1,n,n,crc,crc)
            acks.append(dict(entityType=3,methodId=150,payload=body.encode('hex')))
        replies = [dict(sequence=self.streams)]
        self.assertEqual(check_streams(initial,replies,acks),4)
        for i in (5,-1,-2):
            self.assertRaises(AssertionError,check_streams,initial,replies,
                              [a for a in acks if a is not acks[i]])


if __name__=='__main__':
    unittest.main()
