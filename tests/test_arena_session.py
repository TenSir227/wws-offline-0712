# coding: utf-8
"""Exercise the same port/arena calls as the worker, with a memory-only QA dock."""
import cStringIO
import json
import os
import pickle
import sqlite3
import struct
import sys
import unittest
import zlib

from test_arena_duel import HAKURYU, MIDWAY, cell, raw
from test_arena_orders import order, FixedDrop
from arena_air import (ASSIGN_ORDER, CHANGE_GOAL, CANCEL_ALL, ATTACK_SHIP, ATTACK_GROUND,
                       ESCORT_PLANE, FRIEND_PLANE, POINT, LAND, LAUNCH, LAUNCHING,
                       FLY, IN_LAND_QUEUE, LANDING, PREPARING, READY)
from arena_afterbattle import FIELDS
from arena_consumables import CONTROL
from arena_effects import BOT, PLAYER, BOMB
import native_bootstrap
import native_msgpack
import port_arena
import port_store

# Eight groups from the 1219756 UI test ship, including FlightControl 3348967120.
MODULES = (3318492880,3329076944,3348967120,3348868816,3349098192,3349032656)


class Clock(object):
    now = 1797086000.
    def time(self):
        return self.now


class Session(unittest.TestCase):
    def setUp(self):
        # These order/landing fixtures use the small, isolated carrier scene.
        original = os.environ.copy()
        self.addCleanup(lambda:(os.environ.clear(),os.environ.update(original)))
        os.environ['WWS0712_UI_TEST']='1'
        for key in ('WWS0712_FLEET','WWS0712_QA_FLEET','WWS0712_RANDOM_BATTLE','WWS0712_BATTLE_MAP'):
            os.environ.pop(key,None)
        self.addCleanup(setattr,sys,'stdout',sys.stdout)
        sys.stdout = cStringIO.StringIO()
        self.addCleanup(setattr,port_arena,'time',port_arena.time)
        self.clock = port_arena.time = Clock()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute('CREATE TABLE dock(id INTEGER PRIMARY KEY,data BLOB NOT NULL)')
        self.db.execute('CREATE TABLE profile(id INTEGER PRIMARY KEY,credits INTEGER,activeShip INTEGER)')
        self.start = native_bootstrap.starter(qa=True)
        sid,row = self.start['ships'][1]
        self.assertEqual(sid,HAKURYU)
        self.start['ships'][1] = (sid,row[:2]+(struct.pack('<6I',*MODULES),row[3]))
        with self.db:
            port_store.save(self.db,self.start)
        self.arena = port_arena.Arena(self.db)
        self.log = []

    def send(self,method,data='',entity=1,login=1):
        response = self.arena.handle(dict(loginNumber=login,entityType=entity,
                                          methodId=method,payload=data.encode('hex')))
        if response:
            self.capture(response)
        return response

    def capture(self,response):
        for msg in response.get('wireMessages',[]):
            # World creation uses extended Variable8. Keep live drops small.
            if msg['id'] in (141,148,149):
                self.assertLess(len(raw(msg)),255,msg['id'])
            if msg['id'] in (79,93,113,125,126,130,133,141,148,149):
                self.log.append((self.clock.now,msg['id'],raw(msg)))

    def tick(self,seconds):
        self.clock.now += seconds
        response = self.arena.tick()
        self.capture(response)
        return response

    def advance(self,seconds,until=None):
        for _ in xrange(int(seconds*8)):
            self.tick(.125)
            if self.arena.phase!='running' or until and until():
                break

    def queue(self,sid=HAKURYU,queue=1,login=1):
        raw = '\2\1'+struct.pack('<qqii',sid,queue,0,-1)
        return self.send(152,raw,3,login)

    def play(self,sid=HAKURYU,queue=1):
        a = self.arena
        self.assertEqual(self.queue(sid,queue)['sequence'][0]['name'],'onEnqueued')
        self.assertEqual(self.tick(3.)['sequence'][0]['name'],'onPrepareingForBattle')
        self.assertEqual(self.tick(.6)['sequence'][0]['name'],'onGameRoomStateInit')
        self.tick(.75)
        self.assertEqual(a.phase,'avatar')
        self.send(146)
        self.assertEqual(a.phase,'world')
        self.send(15,struct.pack('<I',PLAYER))
        self.assertEqual(a.phase,'boarding')
        start = self.send(19,cell())
        history=a.w.method('Avatar','receiveChatHistory',[zlib.compress(port_arena.pack([]))])
        self.assertEqual(start['wireMessages'].count(history),1)
        frames = [struct.unpack('<I6f',raw(m)) for m in start['wireMessages'] if m['id']==28]
        self.assertEqual([f[0] for f in frames],[PLAYER,BOT])
        self.assertTrue(all(f[4:6]==(0.,0.) for f in frames))
        self.assertEqual(a.phase,'countdown')
        self.assertEqual(start['wireMessages'][-4:],a.battle_clock(10,port_arena.BATTLE_COUNTDOWN))
        self.assertFalse(self.send(ASSIGN_ORDER,order(0,ATTACK_SHIP)))
        self.assertEqual(self.tick(9.)['wireMessages'],a.battle_clock(1))
        self.assertEqual(a.duel.clock,0.)
        start = self.tick(1.)
        clock = a.battle_clock(port_arena.DURATION,port_arena.BATTLE_STARTED)
        self.assertEqual(start['wireMessages'][:len(clock)],clock)
        self.assertEqual(len(start['wireMessages'])-len(clock),len(a.air.groups))
        self.assertTrue(all(g['state']==PREPARING for g in a.air.groups))
        a.air.pattern_rng.seed(712)
        a.air.combat_rng.seed(712)
        self.assertEqual(a.phase,'running')
        a.duel.secondaries.guns = {PLAYER:[],BOT:[]}
        self.assertEqual(a.battle_started,self.clock.now)
        if sid==HAKURYU:
            self.assertEqual([g['kind'] for g in a.air.groups],['Fighter']*3+['Bomber']*3+['Dive']*2)
        return a.duel

    def test_surviving_ally_can_be_watched_only_after_player_sinks(self):
        os.environ['WWS0712_QA_FLEET']='1'
        self.queue()
        for dt in (3.,.6,.75):self.tick(dt)
        self.send(146)
        self.send(149,struct.pack('<I',1))
        self.send(138)
        self.tick(port_arena.COUNTDOWN_SECONDS+.1)
        a=self.arena
        self.assertEqual(a.phase,'running')
        d=a.duel
        self.assertEqual(a.extras[0]['team'],0)
        ally=a.extras[0]['id']
        # cmdBindToVehicle uses the player number in the public roster.
        follow=struct.pack('<I',3)
        self.assertFalse(self.send(149,follow))
        d.score(False,d.hp,target=PLAYER,owner=BOT)
        self.assertFalse(d.hp)
        self.assertIsNone(d.outcome)
        # Without the roster change, the client keeps the dead player's
        # controls on screen instead of enabling the spectator actions.
        dying=self.tick(.25)['wireMessages']
        status=a.w.method('Avatar','onGameRoomStateChanged',[port_arena.pack([
            [(port_arena.PLAYER_ID,1),(port_arena.PLAYER_ALIVE,False)],
            [(port_arena.PLAYER_ID,2),(port_arena.PLAYER_FRAGS,1)]])])
        self.assertIn(status,dying)
        self.assertFalse(a.roster_updates())
        for number in (0,1,2,4,ally,777):
            self.assertFalse(self.send(149,struct.pack('<I',number)))
        for malformed in ('',follow[:2],follow+'\0'):
            self.assertFalse(self.send(149,malformed))
        old=(a.at,a.remaining,a.battle_started,d.clock,d.hp)
        messages=self.send(149,follow)['wireMessages']
        self.assertEqual([v['id'] for v in messages],[23,26,30])
        self.assertEqual(raw(messages[0]),struct.pack('<II',port_arena.LOCAL_AVATAR_ID,ally))
        self.assertEqual(raw(messages[-1]),'\0'*24)
        self.assertEqual(a.phase,'running')
        self.assertEqual((a.at,a.remaining,a.battle_started,d.clock,d.hp),old)
        self.assertFalse(self.send(34,cell()+struct.pack('<f',1.)))
        d.score(False,d.fleet.ships[ally].hp,target=ally,owner=BOT)
        self.assertFalse(self.send(149,follow))

    def test_radio_uses_own_avatar_id_preserves_channel_and_context(self):
        self.play()
        for public,cmd,first,second in [(0,10,0,0),(1,7,2001,0x100000002L)]:
            out=self.send(159,struct.pack('<BBIQ',public,cmd,first,second))
            self.assertTrue(out['battleInput'])
            reset,event=out['wireMessages']
            self.assertEqual(reset,port_arena.select())
            self.assertEqual(event['id'],128)
            self.assertEqual(raw(event),struct.pack('<BiBIQ',public,2,cmd,first,second))
        self.assertEqual(self.arena.phase,'running')

    def test_radio_is_quiet_outside_battle_or_on_partial_input(self):
        msg=struct.pack('<BBIQ',0,8,0,0)
        self.assertFalse(self.send(159,msg))
        self.play()
        for data in ('',msg[:-1],msg+'0','\2'+msg[1:]):
            self.assertFalse(self.send(159,data))
        self.send(137)
        self.assertFalse(self.send(159,msg))

    def dock(self,early=False,automatic=False,ready=True):
        a = self.arena
        if automatic:
            self.tick(6.)
        else:
            exiting = self.send(137)
            self.assertEqual(bool(exiting['wireMessages']),early)
        self.assertEqual(a.phase,'returning')
        self.assertFalse(self.send(137))
        self.tick(.75)
        self.assertEqual(a.phase,'account')
        if ready:
            calls = self.send(187,'',3)['sequence']
        else:
            calls = self.tick(port_arena.ACCOUNT_LOAD_TIMEOUT)['sequence']
        self.assertEqual(calls[0]['name'],'receiveActiveShip')
        self.assertEqual(calls[-1]['name'],'onAccountReallyCreated')
        self.assertFalse(any(v.get('resourceId')==0x102 for v in calls))
        if early:
            self.assertEqual(a.phase,'port')
            return
        self.assertEqual(a.phase,'results')
        self.assertFalse(self.send(187,'',3))
        self.assertFalse(self.tick(a.results_due-self.clock.now-.125))
        results = self.tick(.125)['sequence']
        self.assertEqual(len(results),1)
        self.assertEqual(a.phase,'port')
        self.assertEqual(results[0]['resourceId'],0x102)
        self.assertFalse(self.tick(1.))
        uid = a.identifier
        owner,identity,end,common,private,players,_ = native_msgpack.loads(
            zlib.decompress(results[0]['data'].decode('hex')))
        self.assertEqual((owner,identity,end),(1,uid,int(a.battle_started)+a.report['seconds']))
        info = dict(zip(FIELDS['common'],common))
        self.assertEqual(info['team_build_type_id'],2 if a.queue==2 else 0)
        self.assertEqual(info['winner_team_id'],{'win':0,'loss':1,'draw':-1}[a.report['outcome']])
        self.assertEqual(info['start_dt'],int(a.battle_started))
        self.assertEqual(info['duration_sec'],a.report['seconds'])
        return dict(zip(FIELDS['player'],players[1]))

    def test_eight_squadrons_to_native_results_and_second_battle(self):
        d = self.play()
        d.effects.dispersion_rng.seed(1234)
        a = self.arena
        escort = order(0,ESCORT_PLANE,FRIEND_PLANE,a.air.groups[3]['plane_id'])
        for index in (3,0,4,5,6,7):
            reply = self.send(ASSIGN_ORDER,order(index,ATTACK_SHIP) if index else escort)
            self.assertEqual([raw(m) for m in reply['wireMessages'] if m['id']==93],
                             [struct.pack('<BBB',index,ATTACK_SHIP if index else ESCORT_PLANE,1)])
        # Reissue strikes as groups actually return. Count deck state packets
        # independently from the report, including launches delayed by fire.
        launches = []
        for step in xrange(400*8):
            if a.air.deck_closed and a.air.sorties<10:
                self.send(21,cell('b',CONTROL))
            if step>=110*8 and step%16==0:
                for group in a.air.groups[3:]:
                    if group['state'] in (PREPARING,READY) and 'order' not in group and group['loaded']:
                        idx = group['index']
                        reply = self.send(ASSIGN_ORDER,order(idx,ATTACK_SHIP))
                        self.assertEqual([raw(m) for m in reply['wireMessages'] if m['id']==93],
                                         [struct.pack('<BBB',idx,ATTACK_SHIP,1)])
                        launches.extend(ord(raw(m)[0]) for m in reply['wireMessages']
                                        if m['id']==84 and ord(raw(m)[1])==LAUNCHING)
            reply = self.tick(.125)
            launches.extend(ord(raw(m)[0]) for m in reply.get('wireMessages',())
                            if m['id']==84 and ord(raw(m)[1])==LAUNCHING)
            if a.phase!='running':
                break
        self.assertEqual((a.phase,d.outcome),('finished','win'))
        report = a.report
        self.assertEqual(report['airDamage']+report['fireDamage']+report['floodDamage'],
                         d.enemy_full+d.enemy_repair.restored)
        self.assertEqual(report['damage'],report['airDamage']+report['fireDamage']+report['floodDamage'])
        self.assertEqual(set(launches[:6]),set((0,3,4,5,6,7)))
        self.assertGreaterEqual(len(launches),8)
        self.assertEqual(report['sorties'],len(launches))
        self.assertLessEqual(d.stats['bombHits'],d.shots['bomb'])
        self.assertGreaterEqual(report['planesDown'],3)
        self.assertEqual(report['planesDown'],a.air.down)
        for field in ('bombHits','torpedoHits','planesLost','credits','xp','crewXP','freeXP'):
            self.assertGreater(report[field],0,field)
        self.assertEqual(self.send(ASSIGN_ORDER,order(3,ATTACK_SHIP)),{})
        a.settle('left')
        native = self.dock()
        for source,target in (('hits_bomb','bombHits'),('hits_tbomb','torpedoHits'),
                              ('RIBBON_BOMB_PENETRATION','bombHits'),('RIBBON_TORPEDO','torpedoHits'),
                              ('planes_lost','planesLost'),('RIBBON_PLANE','planesDown')):
            self.assertEqual(native[source],report[target])
        self.assertEqual(native['damage_bomb']+native['damage_tbomb']+native['damage_fire']+native['damage_flood'],report['damage'])
        self.assertEqual(native['shots_tbomb'],d.shots['airTorpedo'])
        self.assertEqual(native['shots_bomb'],d.shots['bomb'])
        self.assertEqual(native['received_damage_main_he']+native['received_damage_fire'],report['received'])
        state = port_store.read(self.db)
        self.assertEqual(state['arenaHistory'],[report])
        for key in ('credits','freeXP'):
            self.assertEqual(state['wallet'][key]-self.start['wallet'][key],report[key])
        self.assertEqual(dict(state['ships'])[HAKURYU][1],report['xp'])
        other = self.play(MIDWAY,queue=2)
        self.assertEqual(len(other.air.groups),6)
        self.assertEqual(other.stats['sorties'],0)
        self.assertFalse(other.shots)
        self.advance(1.)
        self.dock(early=True)
        after = port_store.read(self.db)
        self.assertEqual(after['wallet'],state['wallet'])
        self.assertEqual(after['arenaHistory'][1],report)
        self.assertEqual(after['arenaHistory'][0]['outcome'],'left')
        self.assertGreater(after['arenaHistory'][0]['id'],report['id'])

    def test_beginner_return_updates_the_dock_and_keeps_previous_progress_in_the_report(self):
        state = native_bootstrap.starter()
        with self.db:
            port_store.save(self.db, state)
        for number, outcome in enumerate(('win','left','loss','draw','win','win'), 1):
            before = port_store.read(self.db)['accountPoints']
            duel = self.play(sid=state['activeShip'], queue=2)
            early = outcome == 'left'
            if not early:
                duel.outcome = outcome
                self.tick(.25)
                self.assertEqual(self.arena.phase, 'finished')
                self.arena.prepare_results()
                private = native_msgpack.loads(zlib.decompress(
                    self.arena.result_stream['data'].decode('hex')))[4]
                fields = dict(zip(FIELDS['private'], private))
                self.assertEqual(fields['account_points_prev'], before)
                self.assertEqual(fields['account_prev_tier'], native_bootstrap.account_tier(before))
            self.dock(early=early, automatic=not early)
            self.assertEqual(self.arena.account_generation, number)
            streams = [call for call in self.arena.deltas if call.get('resourceId') == 0x10d]
            current = port_store.read(self.db)['accountPoints']
            self.assertEqual(current, before + int(not early))
            if early:
                self.assertEqual(streams, [])
            else:
                self.assertEqual(len(streams), 1)
                stats = pickle.loads(zlib.decompress(streams[0]['data'].decode('hex')))[1][1]
                self.assertEqual((stats['accPoints'], stats['accTier']),
                                 (current, 3 if current == 5 else 2))

    def test_loss_and_automatic_return_without_interruption(self):
        d = self.play()
        self.advance(500.)
        self.assertEqual((d.outcome,d.hp),('loss',0))
        self.assertEqual(d.stats['received'],d.full)
        self.assertEqual(self.dock(automatic=True,ready=False)['is_alive'],False)
        self.assertEqual(len(port_store.read(self.db)['arenaHistory']),1)

    def test_cold_load_does_not_start_or_return_early(self):
        self.queue()
        for dt in (3.,.6,.75,45.,30.):
            self.tick(dt)
        self.assertEqual(self.arena.phase,'avatar')
        self.assertTrue(self.arena.slow_load_logged)
        self.send(146)
        self.send(15,struct.pack('<I',PLAYER))
        self.assertFalse(self.arena.slow_load_logged)
        self.assertFalse(self.tick(95.))
        self.assertEqual(self.arena.phase,'boarding')
        self.assertNotIn('arenaHistory',port_store.read(self.db))
        self.assertTrue(self.send(138)['wireMessages'])
        self.assertFalse(self.send(19,cell()))
        self.assertEqual(self.arena.phase,'countdown')
        self.tick(port_arena.COUNTDOWN_SECONDS)
        self.assertEqual(self.arena.phase,'running')
        self.assertEqual(self.arena.duel.clock,0.)

    def test_boarding_timeout_recovers_without_settling_or_accepting_late_ready(self):
        self.queue()
        for dt in (3.,.6,.75):
            self.tick(dt)
        self.send(146)
        self.tick(12.)
        self.assertEqual(self.arena.phase,'boarding')
        self.tick(port_arena.SCENE_LOAD_TIMEOUT)
        self.assertEqual(self.arena.phase,'returning')
        self.assertFalse(self.send(138))
        self.tick(.75)
        calls=self.send(187,'',3)['sequence']
        self.check_load_notice(calls, u'等待战场就绪')
        self.assertFalse(self.send(187,'',3))
        self.assertFalse(self.tick(3.))
        self.assertEqual(self.arena.phase,'port')
        self.assertNotIn('arenaHistory',port_store.read(self.db))
        self.assertEqual(self.queue()['sequence'][0]['name'],'onEnqueued')

    def check_load_notice(self,calls,stage):
        self.assertEqual(calls[-3]['name'],'onAccountReallyCreated')
        self.assertEqual(calls[-2],port_arena.call('onDequeued','\0'))
        self.assertEqual(sum(c.get('name')=='onDequeued' for c in calls),1)
        self.assertEqual([c['resourceId'] for c in calls if 'resourceId' in c],[0x104])
        msg=pickle.loads(zlib.decompress(calls[-1]['data'].decode('hex')))
        self.assertEqual(msg['typeId'],11)
        text=pickle.loads(zlib.decompress(msg['data'])).decode('utf-8')
        self.assertIn(stage,text)
        self.assertIn(u'已返回港口',text)
        self.assertIn(u'本局未结算',text)
        self.assertIn(u'重新排队',text)
        self.assertIsNone(self.arena.load_timeout_stage)

    def test_pre_world_timeout_notifies_once_even_without_account_ready(self):
        self.queue()
        for dt in (3.,.6,.75,port_arena.SCENE_LOAD_TIMEOUT):
            self.tick(dt)
        self.assertEqual(self.arena.phase,'world')
        self.assertFalse(self.send(146))
        self.send(15,struct.pack('<I',port_arena.SELF))
        self.assertEqual(self.arena.phase,'boarding')
        self.assertTrue(self.send(138)['wireMessages'])
        self.assertEqual(self.arena.phase,'returning')
        self.tick(.75)
        self.assertEqual(self.arena.phase,'account')
        self.check_load_notice(self.tick(port_arena.ACCOUNT_LOAD_TIMEOUT)['sequence'], u'创建战斗')
        self.assertFalse(self.send(187,'',3))
        self.assertNotIn('arenaHistory',port_store.read(self.db))
        self.play()
        self.dock(early=True)

    def test_incompatible_login_map_list_rejects_before_room(self):
        from BattleDefinitions import dock_map_keys
        # A service-only launch can keep the previous map rotation alive.
        # A stale port must never index a full-fleet map in its small list.
        before=port_store.read(self.db)
        for small in (True,False):
            os.environ['WWS0712_FLEET']='0' if small else '1'
            self.arena.login_maps=dock_map_keys()
            os.environ['WWS0712_FLEET']='1' if small else '0'
            calls=self.queue()['sequence']
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0],port_arena.call('onDequeued','\0'))
            msg=pickle.loads(zlib.decompress(calls[1]['data'].decode('hex')))
            self.assertEqual(msg['typeId'],11)
            body=pickle.loads(zlib.decompress(msg['data'])).decode('utf-8')
            self.assertIn(u'地图列表',body)
            self.assertIn(u'重启',body)
            self.assertEqual(self.arena.phase,'port')
            self.assertIsNone(self.arena.ship)
            self.assertEqual(before,port_store.read(self.db))
        self.arena.login_maps=dock_map_keys()
        self.assertEqual(self.queue()['sequence'][0]['name'],'onEnqueued')

    def test_recover_during_queue_closes_wait_and_preserves_dock(self):
        before=port_store.read(self.db)
        self.queue()
        self.tick(3.)
        self.assertEqual(self.arena.phase,'preparing')
        calls=self.arena.recover()['sequence']
        self.assertEqual(calls[0],port_arena.call('onDequeued','\0'))
        self.assertEqual(calls[1]['resourceId'],0x104)
        self.assertEqual(self.arena.phase,'port')
        self.assertEqual(before,port_store.read(self.db))
        self.assertEqual(self.queue()['sequence'][0]['name'],'onEnqueued')

    def test_recover_while_loading_notifies_once_then_resets(self):
        before=port_store.read(self.db)
        self.queue()
        for dt in (3.,.6,.75):self.tick(dt)
        self.send(146)
        self.assertEqual(self.arena.phase,'world')
        self.assertFalse(self.arena.recover())
        self.assertEqual(self.arena.phase,'world')
        self.send(15,struct.pack('<I',port_arena.SELF))
        self.assertEqual(self.arena.phase,'boarding')
        self.assertTrue(self.send(138)['wireMessages'])
        self.assertEqual(self.arena.phase,'returning')
        self.tick(.75)
        calls=self.send(187,'',3)['sequence']
        self.assertEqual(calls[-2],port_arena.call('onDequeued','\0'))
        msg=pickle.loads(zlib.decompress(calls[-1]['data'].decode('hex')))
        body=pickle.loads(zlib.decompress(msg['data'])).decode('utf-8')
        self.assertIn(u'加载场景',body)
        self.assertNotIn(u'超时',body)
        self.assertIn(u'本局未结算',body)
        self.assertFalse(self.send(187,'',3))
        self.assertEqual(before,port_store.read(self.db))
        self.play()
        self.dock(early=True)

    def test_early_recovery_waits_for_avatar_initialization_without_starting(self):
        before=port_store.read(self.db)
        self.queue()
        for dt in (3.,.6,.75): self.tick(dt)
        self.assertEqual(self.arena.phase,'avatar')
        self.assertFalse(self.arena.recover())
        self.assertFalse(self.tick(.25))
        self.assertTrue(self.send(146)['wireMessages'])
        self.assertEqual(self.arena.phase,'world')
        self.send(15,struct.pack('<I',port_arena.SELF))
        self.assertTrue(self.send(19,cell())['wireMessages'])
        self.assertEqual(self.arena.phase,'returning')
        self.assertFalse(self.send(138))
        self.tick(.75)
        self.check_load_notice(self.send(187,'',3)['sequence'],u'创建战斗')
        self.assertEqual(before,port_store.read(self.db))

    def test_interrupted_load_stops_even_if_initialization_never_finishes(self):
        self.queue()
        for dt in (3.,.6,.75): self.tick(dt)
        self.arena.recover()
        self.tick(2.)
        self.assertEqual(self.arena.phase,'world')
        self.tick(6.)
        self.assertEqual(self.arena.phase,'boarding')
        self.tick(port_arena.LOAD_CANCEL_GRACE-8.)
        self.assertEqual(self.arena.phase,'returning')
        self.assertFalse(self.send(138))
        self.assertIsNone(self.arena.report)
        self.tick(.75)
        self.check_load_notice(self.send(187,'',3)['sequence'],u'创建战斗')
        self.assertNotIn('arenaHistory',port_store.read(self.db))

    def test_queue_cancel_world_timeout_and_draw(self):
        self.queue()
        self.assertEqual(self.send(143,'\2\2',3)['sequence'][0]['name'],'onDequeued')
        self.queue()
        for dt in (3.,.6,.75,port_arena.SCENE_LOAD_TIMEOUT,port_arena.LOAD_CANCEL_GRACE):
            self.tick(dt)
        self.assertEqual(self.arena.phase,'returning')
        self.tick(.75)
        self.send(187,'',3)
        self.assertNotIn('arenaHistory',port_store.read(self.db))
        self.play()
        self.tick(port_arena.DURATION)
        self.assertEqual(self.arena.report['outcome'],'draw')
        self.dock()

    def test_next_match_requested_during_the_port_to_results_gap(self):
        self.play()
        self.tick(port_arena.DURATION)
        arena=self.arena
        self.tick(port_arena.RETURN_DELAY_SECONDS)
        self.tick(.75)
        self.assertEqual(self.send(187,'',3)['sequence'][-1]['name'],'onAccountReallyCreated')
        self.assertEqual(arena.phase,'results')
        self.assertFalse(self.queue(MIDWAY))
        calls=self.tick(arena.results_due-self.clock.now)['sequence']
        self.assertEqual(calls[0]['resourceId'],0x102)
        self.assertEqual(calls[1]['name'],'onEnqueued')
        self.assertEqual(arena.phase,'queued')

    def test_player_name_reaches_battle_roster_and_results(self):
        from native_bootstrap import player_name_bytes
        name=u'\u6d77\u98ce 07'
        self.start['playerName']=name
        with self.db:
            port_store.save(self.db,self.start)
        self.play()
        a=self.arena
        player=dict(port_arena.roster(a.ship,a.bot)[0])
        self.assertEqual(player[port_arena.PLAYER_FIELDS.index('name')],player_name_bytes(self.start))
        self.tick(port_arena.DURATION)
        self.assertEqual(self.dock()['name'],name.encode('utf-8'))

    def replay(self,manual):
        """Only times, command IDs and scene coordinates from one UI-test run."""
        d = self.play()
        # The recorded commands assume all aircraft survive to release.
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        with open(os.path.join(os.path.dirname(__file__),'fixtures','hakuryu_orders.json'),'rb') as f:
            inputs = json.load(f)
        self.assertEqual(len(inputs),47)
        self.assertEqual(set(m for _,m,_ in inputs),set([21,45]))
        for when,method,arguments in inputs:
            self.advance(when-d.clock)
            data = str(arguments).decode('hex')
            if not manual and method==ASSIGN_ORDER and ord(data[1])==ATTACK_GROUND:
                continue
            self.send(method,cell()+data)
        self.advance(10.)
        return d

    def test_replay_manual_orders_at_empty_water_do_not_repeat_payload(self):
        d = self.replay(True)
        releases = [ord(data[0]) for _,mid,data in self.log if mid==133]
        self.assertEqual(sorted(releases),[3,4,5])
        self.assertEqual(d.shots['airTorpedo'],12)
        self.assertEqual(d.stats['torpedoHits'],0)
        self.assertEqual(d.damage,0)
        denied = [struct.unpack('<BBB',data) for _,mid,data in self.log if mid==93]
        for i in (3,4,5):
            self.assertIn((i,ATTACK_SHIP,0),denied)
        self.assertNotIn('arenaHistory',port_store.read(self.db))

    def test_replay_without_manual_drop_tracks_the_moving_ship(self):
        d = self.replay(False)
        self.assertEqual(sorted(ord(buf[0]) for _,mid,buf in self.log if mid==133),[3,4,5])
        self.assertGreater(d.stats['torpedoHits'],0)
        self.assertLessEqual(d.stats['torpedoHits'],d.shots['airTorpedo'])
        self.assertEqual(d.stats['airDamage']+d.stats['fireDamage'],d.damage)
        self.assertEqual(d.enemy_full-d.enemy_hp+d.enemy_repair.restored,d.damage)
        self.assertGreater(d.damage,0)
        self.assertEqual(d.stats['bombHits'],0)
        self.assertEqual(sum(data=='\1' for _,mid,data in self.log if mid==79),d.stats['torpedoHits'])

    def test_bombing_animation_precedes_release_and_delayed_impacts(self):
        d = self.play()
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        key = d.air.groups[6]['plane_id']
        self.assertTrue(self.send(ASSIGN_ORDER,order(6,ATTACK_SHIP)))
        self.advance(35.+d.air.groups[6]['ready_at'],lambda:d.air.groups[6]['spent'])
        self.assertEqual(d.shots['bomb'],0)
        self.assertEqual(d.damage,0)
        self.assertTrue(d.air.groups[6]['loaded'])
        self.assertEqual([m for _,m,_ in self.log if m in (148,113,130,133)],[148])
        self.advance(5.,lambda:d.shots['bomb'])
        self.assertEqual(d.shots['bomb'],4)
        self.assertEqual(d.damage,0)
        stages = [(t,m) for t,m,buf in self.log if m in (148,113,130,133)]
        self.assertEqual([m for t,m in stages],[148,133,130,113])
        self.assertGreater(stages[1][0],stages[0][0])
        self.assertEqual(stages[2][0],stages[1][0])
        self.assertAlmostEqual(stages[3][0]-stages[2][0],d.air.groups[6]['params']['delay'],delta=.13)
        self.assertFalse(d.air.groups[6]['loaded'])
        self.advance(2.)
        self.assertEqual([struct.unpack('<qI',buf)[1] for _,m,buf in self.log if m==125 and
                          struct.unpack_from('<q',buf)[0]==key],[3,1,9,13,3])
        drop = next(buf for t,m,buf in self.log if m==133)
        index,x,y,z,vx,vy,vz = struct.unpack('<B6f',drop)
        self.assertEqual((index,y,vy),(6,0.,0.))
        self.assertTrue(0.<abs(vx)+abs(vz)<5.)
        # Random points can catch a moving target. Account for each result
        # rather than requiring a miss on a particular set of offsets.
        self.assertLessEqual(d.stats['bombHits'],d.shots['bomb'])
        self.assertEqual(d.stats['airDamage']+d.stats['fireDamage'],d.damage)
        self.assertEqual(d.enemy_full-d.enemy_hp+d.enemy_repair.restored,d.damage)
        self.assertEqual(d.air.groups[6]['route'][0]['id'],LAND)

    def test_manual_dive_hits_only_on_target_and_can_be_reloaded(self):
        d = self.play()
        # A stationary contact lets this test isolate the manually selected point.
        d._steer_bot = lambda:None
        d.air.enemy_aa = ()
        d.next_bot = 999.
        rng = d.air.pattern_rng
        d.air.pattern_rng = FixedDrop(.9,[(0.,.0625),(.5,.0625),(0.,.81),(.5,.81)])
        d.air.patrol_at = 999.
        group = d.air.groups[7]
        x,y,z = d.bot.position
        self.send(ASSIGN_ORDER,order(7,ATTACK_GROUND,POINT,0,x,z,0))
        self.advance(30.+group['ready_at'],lambda:d.shots['bomb'] and not any(e['kind']==BOMB for e in d.effects.pending))
        # The inner pair crosses the hull, the outer pair clears both sides.
        d.air.pattern_rng = rng
        self.assertEqual((d.stats['bombHits'],d.shots['bomb']),(2,4))
        self.assertEqual(d.stats['airDamage'],3036)
        impact = [(t,ord(buf)) for t,m,buf in self.log if m==79 and ord(buf)!=6]
        self.assertEqual([v for t,v in impact],[21,21])
        self.assertGreater(min(t for t,v in impact),next(t for t,m,buf in self.log if m==133))
        self.assertEqual([struct.unpack('<qI',buf)[1] for _,m,buf in self.log if m==125],[3,1,10,14])
        self.assertEqual(struct.unpack('<B6f',next(buf for t,m,buf in self.log if m==133)),
                         (7,x,y,z,0.,0.,0.))
        self.advance(75.,lambda:group['state']==READY)
        self.assertEqual(group['state'],READY)
        self.assertTrue(group['loaded'])
        self.assertIsNone(group['lock'])
        self.assertNotIn('strike',group)
        prev = d.shots['bomb']
        self.send(ASSIGN_ORDER,order(7,ATTACK_SHIP))
        self.advance(35.)
        self.assertGreater(d.shots['bomb'],prev)

    def test_assign_feedback_and_edit_at_the_lock_boundary(self):
        d = self.play()
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        group = d.air.groups[6]
        accepted = self.send(ASSIGN_ORDER,order(6,ATTACK_SHIP))
        self.assertEqual([raw(m) for m in accepted['wireMessages'] if m['id']==93],
                         [struct.pack('<BBB',6,ATTACK_SHIP,1)])
        uid = group['route'][0]['uniqueID']
        update = self.send(CHANGE_GOAL,order(6,ATTACK_SHIP,angle=64,edit=uid))
        marker = next(raw(m) for m in update['wireMessages'] if m['id']==146)
        self.assertEqual(struct.unpack('<BBBBq3fbB',marker),(6,uid,1,36,BOT,-30.,0.,-15.,1,64))
        self.advance(35.+group['ready_at'],lambda:group['lock'])
        self.assertTrue(group['lock'])
        locked = self.send(CHANGE_GOAL,order(6,ATTACK_SHIP,angle=128,edit=uid))
        self.assertEqual([raw(m) for m in locked['wireMessages'] if m['id']==146],[marker])
        self.assertEqual(group['route'][0]['primaryGoal']['angle'],64)
        rejected = self.send(ASSIGN_ORDER,order(6,ATTACK_SHIP))
        self.assertEqual([m['id'] for m in rejected['wireMessages']],[26,93])
        self.assertEqual(raw(rejected['wireMessages'][1]),struct.pack('<BBB',6,ATTACK_SHIP,0))
        self.advance(7.,lambda:d.shots['bomb']>0)
        self.assertGreater(d.shots['bomb'],0)
        self.assertEqual(d.shots['bomb'],group['count'])
        self.assertEqual(d.shots['bomb']+d.air.lost,4)
        self.advance(3.)
        self.assertEqual(len([m for t,m,buf in self.log if m==133]),1)

    def test_service_can_queue_launch_cancel_and_rearm_for_next_attack(self):
        d = self.play()
        # Random main battery fires can delay recovery past this fixture's
        # deadline. The deck closure and release are tested separately.
        d.next_bot = float('inf')
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        group = d.air.groups[7]
        self.send(ASSIGN_ORDER,order(7,ATTACK_SHIP))
        self.advance(65.+group['ready_at'],lambda:group['spent'] and group['state']==PREPARING)
        self.assertEqual(group['state'],PREPARING)
        deadline = group['ready_at']
        prequeue = self.send(ASSIGN_ORDER,order(7,LAUNCH))
        self.assertEqual([m['id'] for m in prequeue['wireMessages']],[26,145])
        self.assertFalse(self.send(ASSIGN_ORDER,order(7,LAUNCH)))
        self.assertTrue(self.send(CANCEL_ALL,cell('B',7)))
        self.assertNotIn('order',group)
        self.assertEqual(group['ready_at'],deadline)
        self.send(ASSIGN_ORDER,order(7,ATTACK_SHIP))
        self.assertEqual(group['route'][0]['id'],ATTACK_SHIP)
        self.advance(deadline-d.clock-.125)
        self.assertEqual(group['state'],PREPARING)
        self.assertEqual(d.air.sorties,1)
        self.assertEqual(d.shots['bomb'],4)
        self.advance(25.,lambda:d.air.sorties==2)
        self.assertGreaterEqual(d.clock,deadline)
        self.assertEqual(group['state'],LAUNCHING)
        self.assertTrue(group['loaded'])
        self.assertEqual(d.air.sorties,2)
        self.advance(45.,lambda:d.shots['bomb']>4)
        self.assertEqual(d.shots['bomb'],8)
        self.assertEqual([ord(buf[0]) for t,m,buf in self.log if m==133],[7,7])

    def test_burning_deck_holds_a_return_until_damage_control(self):
        d = self.play()
        d.next_bot = float('inf')
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        group = d.air.groups[7]
        self.assertTrue(self.send(ASSIGN_ORDER,order(7,LAUNCH)))
        self.advance(45.,lambda:group['state']==FLY)
        self.assertEqual(group['state'],FLY)
        for _ in range(4):
            d.score(False,150)
        self.assertTrue(d.air.deck_closed)
        self.assertTrue(self.send(ASSIGN_ORDER,order(7,LAND)))
        self.advance(14.,lambda:group['state']==IN_LAND_QUEUE)
        self.assertEqual(group['state'],IN_LAND_QUEUE)
        self.assertNotIn(LANDING,d.air.active)
        self.assertTrue(self.send(21,cell('b',CONTROL)))
        self.advance(1.,lambda:group['state']==LANDING)
        self.assertFalse(d.air.deck_closed)
        self.assertEqual(group['state'],LANDING)
        self.advance(20.,lambda:group['state']==READY)
        self.assertEqual(group['state'],READY)
        self.assertEqual(d.air.sorties,1)

    def test_drop_loses_one_or_all_aircraft_before_release(self):
        d = self.play()
        d.air.enemy_aa = ()
        d.air.patrol_at = 999.
        for index in (6,7):
            self.send(ASSIGN_ORDER,order(index,ATTACK_SHIP))
            group = d.air.groups[index]
            self.advance(35.+max(0.,group['ready_at']-d.clock),lambda:group['spent'])
            self.assertEqual(group['strike']['phase'],'dropping')
            for _ in range(1 if index==6 else group['count']):
                d.air._air_loss(self.arena.w,[],group,BOT)
            self.advance(5.,lambda:'strike' not in group or group['strike']['phase']=='exit')
            self.assertEqual(d.shots['bomb'],3)
        self.assertNotIn('strike',group)
        self.assertEqual(group['state'],PREPARING)
        self.assertEqual([ord(buf[0]) for _,m,buf in self.log if m==133],[6])
        self.assertEqual([struct.unpack_from('<qBBB',buf)[3] for _,m,buf in self.log if m==148],[4,4])
        self.assertEqual([struct.unpack_from('<q',b)[0] for _,m,b in self.log if m==113],
                         [d.air.groups[6]['plane_id']])
        self.assertLessEqual(d.stats['bombHits'],3)
