# coding: utf-8
"""Exercise rendered forms and art through the real loopback HTTP service."""
import httplib
import os
import re
import sqlite3
import sys
import tempfile
import unittest
import urllib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'server'))
import port_arsenal
import port_store
import port_tiny
import port_web


PAGES = ('armory', 'shop', 'inventory', 'profile', 'guide', 'settings')
ISHIZUCHI, FLINT = 4286527184, 3553540080
CAMOUFLAGE, ZULU = 4293849008, 4293750704


class PortWebTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix='wws0712-port-web-')
        self.addCleanup(os.rmdir, folder)
        self.path = os.path.join(folder, 'test.sqlite3')
        self.prefs = os.path.join(folder, 'nonexistent-preferences.xml')
        self.addCleanup(self.remove_database)
        self.initial = port_store.load_profile(self.path, self.prefs, qa=True)
        self.events = []
        self.server = port_web.start(self.events.append, port=0, database=self.path)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(self.server.database, self.path)

    def remove_database(self):
        if os.path.isfile(self.path):
            os.remove(self.path)

    def state(self):
        db = sqlite3.connect(self.path)
        try:
            return port_store.read(db)
        finally:
            db.close()

    def request(self, path, params=None):
        conn = httplib.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            if params is None:
                conn.request('GET', path)
            else:
                form = urllib.urlencode({k: v.encode('utf-8') if isinstance(v, unicode) else v
                                         for k, v in params.items()})
                base = 'http://127.0.0.1:%d' % self.server.server_port
                conn.request('POST', path, form, {
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Origin': base, 'Referer': base + path})
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, 200, path)
            self.assertEqual(len(data), int(response.getheader('Content-Length')), path)
            return response.getheader('Content-Type').split(';')[0], data
        finally:
            conn.close()

    def page(self, page, **params):
        mime, body = self.request('/' + page, params or None)
        self.assertEqual(mime, 'text/html')
        return body.decode('utf-8')

    def form(self, page):
        match = re.search(r'name="form" value="([^"]+)"', self.page(page))
        self.assertIsNotNone(match, page)
        return match.group(1)

    def tile(self, html, item):
        match = re.search(r'<article [^>]*data-id="%d"[^>]*>.*?</article>' % item, html, re.S)
        self.assertIsNotNone(match, item)
        return match.group(0)

    def last_delta(self):
        calls = self.events[-1]
        self.assertEqual(calls[0]['name'], 'receiveChanges')
        raw = calls[0]['data'].decode('hex')
        size = ord(raw[0])
        self.assertEqual(size, len(raw) - 1)
        return port_tiny.loads(raw[1:])

    def test_pages_and_all_referenced_images(self):
        images = set()
        for page in PAGES + ('roster',):
            html = self.page(page)
            self.assertIn(u'<title>%s</title>' % port_web.PAGES[page], html)
            # The native clan panel has its own navigation strip.
            for dest in (('roster',) if page == 'roster' else PAGES):
                self.assertIn('href="/%s"' % dest, html)
            images.update(re.findall(r'src="(/art/[^"]+)"', html))
            if page == 'shop':
                self.assertEqual(html.count('data-group="premium"'), 118)
                self.assertIn('data-price="2500"', self.tile(html, ISHIZUCHI))
            if page == 'armory':
                self.assertEqual(len(re.findall(r'<article [^>]*data-group="bundle"', html)), 56)
                self.assertIn(u'弗林特', self.tile(html, 201))
                self.assertIn(u'常规补给', html)
            if page == 'inventory':
                self.assertIn(u'出售', self.tile(html, CAMOUFLAGE))
        mime, css = self.request('/port.css')
        self.assertEqual(mime, 'text/css')
        images.update(re.findall(r'url\([\'"]?(/art/[^\'")]+)', css))
        mime, js = self.request('/port.js')
        self.assertEqual(mime, 'application/javascript')
        self.assertIn('hideDetail', js)
        self.assertGreater(len(images), 200)
        for path in sorted(images):
            mime, data = self.request(str(path))
            if path.endswith('.png'):
                self.assertEqual(mime, 'image/png', path)
                self.assertTrue(data.startswith('\x89PNG\r\n\x1a\n'), path)
            else:
                self.assertEqual(mime, 'image/jpeg', path)
                self.assertTrue(data.startswith('\xff\xd8'), path)
        self.assertEqual(self.events, [])

    def test_modern_technology_tree_shows_research_edges_and_compatibility(self):
        from port_tech_tree import GOLD_TARGETS, SHIPS_1511, TECH_TARGETS
        self.assertIn('href="/tech-tree"', self.page('guide'))
        html = self.page('tech-tree')
        self.assertEqual(len(TECH_TARGETS), 129)
        self.assertEqual(len(GOLD_TARGETS), 370)
        self.assertEqual(len(re.findall(r'<tr id="[A-Z0-9]+">', html)), 499)
        for code in ('PGSD111', 'PASB012', 'PASC507'):
            self.assertNotIn('id="%s"' % code, html)
        for code, label in [('PJSB111', u'XI 鹏'), ('PASA110', u'有旧 RTS 航母'),
                            ('PWSC019', u'15.11 抢先体验'), ('PASA518', u'0.7.12 RTS'),
                            ('PGSA518', u'0.7.12 RTS'), ('PASA598', u'0.7.12 RTS'),
                            ('PASB820', u'0.7.12 原始舰体与涂装'),
                            ('PASA920', u'有同路径旧版舰体，待适配配装或等级'),
                            ('PGSB002', u'0.7.12 高级商店')]:
            row = re.search(r'<tr id="%s">(.*?)</tr>' % code, html).group(1)
            self.assertIn(label, row)
        row = re.search(r'<tr id="PJSB111">(.*?)</tr>', html).group(1)
        self.assertIn('href="#PJSB018"', row)
        self.assertIn(u'已接入', row)
        self.assertIn(u'萨摩', row)
        self.assertIn(u'离线研发', row)
        self.assertIn('id="PJSD111"', html)
        self.assertIn('href="/tech-tree#superships"', self.page('settings'))
        satsuma = SHIPS_1511['PJSB111']
        self.assertTrue(satsuma['models']['PJUH933_SATSUMA'][0]['path'].endswith('JSB052_Satsuma_1945.model'))
        self.assertFalse(satsuma['models']['PJUH933_SATSUMA'][0]['sharedPath'])
        self.assertIn('PCEP121_Permo_11_lvl', satsuma['finishes'])

    def test_offline_settings_edit_balances_research_and_ship_dispersion(self):
        from port_ships import SHIPS
        html = self.page('settings', form=self.form('settings'), operation='currency',
                         currency='gold', amount='12345')
        self.assertIn(u'余额已保存', html)
        self.assertEqual(self.state()['wallet']['gold'], 12345)
        self.assertEqual(self.last_delta()['moneyGL'], 12345-self.initial['wallet']['gold'])
        before = self.state()
        yamato = next(sid for sid,ship in SHIPS.items() if ship['index']=='PJSB018')
        html = self.page('settings', form=self.form('settings'), operation='research', ship=yamato)
        self.assertIn(u'已研发所选战舰', html)
        after = self.state()
        self.assertFalse(dict(after['ships'])[yamato][0])
        self.assertGreater(len(after['ships']), len(before['ships'])+1)
        self.assertEqual((after['wallet'],after['slots']),(before['wallet'],before['slots']))
        self.assertTrue(all(call['name']=='receiveChanges' for call in self.events[-1]))
        html = self.page('settings', form=self.form('settings'), operation='dispersion', ship=yamato, percent=0)
        self.assertIn(u'散布设置已保存', html)
        self.assertEqual(port_store.load_profile(self.path, self.prefs)['shellDispersion'], {yamato:0})
        self.page('settings', form=self.form('settings'), operation='dispersion', ship=yamato, percent=100)
        self.assertNotIn('shellDispersion', self.state())
        html = self.page('settings', form=self.form('settings'), operation='dispersion', ship=yamato, percent=301)
        self.assertIn(u'无法保存', html)
        self.assertNotIn('shellDispersion', self.state())

        self.assertIn(u'航母 RTS 操作指南', html)
        self.assertIn('<option value="3" selected>', html)
        html = self.page('settings', form=self.form('settings'), operation='aiAA', level=5)
        self.assertIn(u'电脑舰防空火力已保存', html)
        self.assertIn('<option value="5" selected>', html)
        self.assertEqual(port_store.load_profile(self.path, self.prefs)['aiAntiAirLevel'], 5)
        html = self.page('settings', form=self.form('settings'), operation='aiAA', level=0)
        self.assertIn(u'无法保存', html)
        self.assertEqual(self.state()['aiAntiAirLevel'], 5)

    def test_offline_settings_choose_computer_difficulty(self):
        html = self.page('settings')
        self.assertIn(u'<option value="2" selected>标准 · 伤害 100%</option>', html)
        html = self.page('settings', form=self.form('settings'), operation='aiLevel', level=3)
        self.assertIn(u'电脑难度已保存', html)
        self.assertIn(u'<option value="3" selected>困难 · 伤害 115%</option>', html)
        self.assertEqual(port_store.load_profile(self.path, self.prefs)['aiDifficulty'], 3)
        for level in (0, 4):
            html = self.page('settings', form=self.form('settings'), operation='aiLevel', level=level)
            self.assertIn(u'无法保存', html)
        self.assertEqual(self.state()['aiDifficulty'], 3)

    def test_offline_settings_choose_dispersion_style(self):
        html = self.page('settings')
        self.assertIn(u'<option value="lesta" selected>', html)
        html = self.page('settings', form=self.form('settings'), operation='dispersionStyle',
                         style='wargaming')
        self.assertIn(u'散布风格已保存', html)
        self.assertEqual(port_store.load_profile(self.path, self.prefs)['dispersionStyle'],
                         'wargaming')
        self.assertIn(u'<option value="wargaming" selected>', html)
        html = self.page('settings', form=self.form('settings'), operation='dispersionStyle',
                         style='unknown')
        self.assertIn(u'无法保存', html)
        self.assertEqual(self.state()['dispersionStyle'], 'wargaming')
        self.page('settings', form=self.form('settings'), operation='dispersionStyle',
                  style='lesta')
        self.assertNotIn('dispersionStyle', self.state())

    def test_offline_settings_choose_armor_style(self):
        html = self.page('settings')
        self.assertIn(u'<option value="stock" selected>', html)
        html = self.page('settings', form=self.form('settings'), operation='armorStyle',
                         style='wiki')
        self.assertIn(u'穿甲结算风格已保存', html)
        self.assertEqual(port_store.load_profile(self.path, self.prefs)['armorStyle'], 'wiki')
        self.assertIn(u'<option value="wiki" selected>', html)
        html = self.page('settings', form=self.form('settings'), operation='armorStyle',
                         style='unknown')
        self.assertIn(u'无法保存', html)
        self.assertEqual(self.state()['armorStyle'], 'wiki')
        self.page('settings', form=self.form('settings'), operation='armorStyle', style='stock')
        self.assertNotIn('armorStyle', self.state())

    def test_player_name_is_validated_saved_and_read_as_unicode(self):
        from native_bootstrap import player_name, player_name_bytes
        name = u'海风 07'
        html = self.page('settings', form=self.form('settings'), operation='playerName', name=name)
        self.assertIn(u'玩家名字已保存', html)
        self.assertIn(u'value="海风 07"', html)
        self.assertEqual(player_name(self.state()),name)
        self.assertEqual(player_name_bytes(self.state()),name.encode('utf-8'))
        self.assertEqual(self.state()['wallet'],self.initial['wallet'])
        encoded = name.encode('utf-8')
        self.assertEqual(self.events, [[dict(name='changeName', data=(chr(len(encoded))+encoded).encode('hex'))]])
        html = self.page('settings', form=self.form('settings'), operation='playerName', name=u'<img>')
        self.assertIn(u'请输入 2–24 个字符', html)
        self.assertEqual(player_name(self.state()),name)
        self.assertEqual(len(self.events),1)

    def test_ship_purchase_and_fleet_after_profile_reload(self):
        tab_a, tab_b = self.form('shop'), self.form('shop')
        self.assertNotEqual(tab_a, tab_b)
        result = self.page('shop', form=tab_a, item=ISHIZUCHI, amount=1)
        self.assertIn(u'已购买', result)
        self.assertIn('data-buy="0"', self.tile(result, ISHIZUCHI))
        self.assertEqual(self.last_delta()['moneyGL'], -2500)
        self.assertEqual(self.last_delta()['freeShipSlots'], -1)
        saved = port_store.load_profile(self.path, self.prefs)
        self.assertEqual(saved['wallet']['gold'], self.initial['wallet']['gold'] - 2500)
        self.assertEqual(saved['slots'], self.initial['slots'] - 1)
        self.assertTrue(dict(saved['ships'])[ISHIZUCHI][0])
        self.assertEqual(saved['hold'][ISHIZUCHI], {4186468272: 1})
        self.assertIn(u'未分配指挥官', self.tile(self.page('profile'), ISHIZUCHI))
        self.assertIn(u'无法完成', self.page('shop', form=tab_b, item=ISHIZUCHI))
        self.assertEqual(self.state(), saved)
        self.assertEqual(len(self.events), 1)

    def test_arsenal_berth_commander_and_ship_specific_skin(self):
        prices = dict((r['id'], r['price']) for r in port_arsenal.offers(self.initial))
        self.assertIn(u'需要战舰', self.tile(self.page('armory'), 101))
        self.assertIn(u'无法完成', self.page('armory', form=self.form('armory'), item=101))
        self.assertEqual(self.state()['wallet']['steel'], self.initial['wallet']['steel'])
        result = self.page('armory', form=self.form('armory'), item=201)
        self.assertIn(u'已入库', result)
        self.assertIn('data-buy="1"', self.tile(result, 101))
        state = self.state()
        self.assertTrue(dict(state['ships'])[FLINT][0])
        self.assertEqual(state['slots'], self.initial['slots'])
        commander = state['lastCrewID']
        self.assertEqual(state['crews'][2][0][commander], FLINT)
        self.assertEqual(next(r[4] for r in state['crews'][1] if r[0] == commander), 4)
        result = self.page('armory', form=self.form('armory'), item=101)
        self.assertIn(u'已拥有', self.tile(result, 101))
        self.assertIn(u'无法完成', self.page('armory', form=self.form('armory'), item=201))
        saved = port_store.load_profile(self.path, self.prefs)
        self.assertEqual(saved['wallet']['steel'], self.initial['wallet']['steel'] - prices[201] - prices[101])
        self.assertEqual(len(saved['hold'][FLINT]), 2)
        self.assertEqual(saved['arsenalRedeemed'], [201, 101])
        self.assertEqual(saved['wallet']['gold'], self.initial['wallet']['gold'])

    def test_fleet_distinguishes_reserve_space_from_free_ship_slots(self):
        import port_crew
        state = self.state()
        state['slots'] = 27
        capacity, rows, (assigned, basket) = state['crews']
        free = capacity - (len(rows) - len(assigned) - len(basket))
        cid = next(iter(assigned))

        def check(available, total):
            page = port_web.render(state, 'profile', '').decode('utf-8')
            self.assertIn(u'剩余船位 27', page)
            self.assertIn(u'预备队空位 %d / %d' % (available, total), page)

        check(free, capacity)
        port_crew.apply(state, 'DisembarkCrew', dict(crewID=cid))
        check(free - 1, capacity)
        port_crew.apply(state, 'IncreaseBarracksCapacity', {})
        check(free + 3, capacity + 4)
        port_crew.apply(state, 'FireCrew', dict(crewID=cid))
        check(free + 4, capacity + 4)

    def test_distinct_enterprises_can_be_found_after_purchase_without_paying_twice(self):
        import struct
        import port_ships
        ids=(3762272240,3751786480)
        page=self.page('shop')
        for sid,edition in zip(ids,(u'原版编号',u'新版编号')):
            spec=port_ships.SHIPS[sid]
            card=self.tile(page,sid)
            self.assertIn(spec['index'],card)
            self.assertIn(edition,card)
            self.assertIn(u'企业',card)
            self.assertIn(u'尚未入港',self.page('shop',form=self.form('shop'),item=sid,operation='locate'))
            before=self.state()
            result=self.page('shop',form=self.form('shop'),item=sid,operation='buy')
            self.assertIn(u'已购买',result)
            self.assertIn('data-locate="1"',self.tile(result,sid))
            now=self.state()
            self.assertEqual(now['wallet']['gold'],before['wallet']['gold']-spec['costGold'])
            self.assertEqual(now['slots'],before['slots']-1)
            self.assertTrue(dict(now['ships'])[sid][0])
            self.assertEqual(self.events[-1][-1]['name'],'receiveActiveShip')
            self.assertEqual(struct.unpack('<I',self.events[-1][-1]['data'].decode('hex'))[0],sid)
            self.assertIn(u'无法完成',self.page('shop',form=self.form('shop'),item=sid,operation='buy'))
            self.assertEqual(self.state(),now)
        profile = self.page('profile')
        for sid in ids:
            tile = self.tile(profile, sid)
            self.assertIn(u'企业', tile)
            self.assertIn('<div class="note">%s' % port_ships.SHIPS[sid]['index'], tile)
        self.assertIn(u'搜索名称或编号', profile)
        saved=self.state()
        for sid in ids+ids[1:]:
            result=self.page('shop',form=self.form('shop'),item=sid,operation='locate')
            self.assertIn(u'已请求选中',result)
            self.assertEqual(self.events[-1],[{'name':'receiveActiveShip','data':struct.pack('<I',sid).encode('hex')}])
            self.assertEqual(self.state(),dict(saved,activeShip=sid))

    def test_tabs_quantities_repeat_submission_and_sale(self):
        tab_a, tab_b = self.form('armory'), self.form('armory')
        inventory_tab = self.form('inventory')
        self.assertNotEqual(tab_a, tab_b)
        initial = self.initial['storage'][CAMOUFLAGE]
        result = self.page('armory', form=tab_a, item=CAMOUFLAGE, amount=3)
        self.assertIn(u'已入库', result)
        self.assertIn(u'× 3', result)
        self.assertEqual(self.last_delta()['moneyCR'], -22500)
        self.assertEqual(self.last_delta()['storage'][CAMOUFLAGE], initial + 3)
        result = self.page('armory', form=tab_a, item=CAMOUFLAGE, amount=3)
        self.assertIn(u'页面已过期或已提交', result)
        self.assertEqual(len(self.events), 1)
        self.assertIn(u'已入库', self.page('armory', form=tab_b, item=ZULU, amount=4))
        self.assertEqual(self.last_delta()['moneyGL'], -32)
        self.assertIn(u'已出售', self.page('inventory', form=inventory_tab, item=CAMOUFLAGE, amount=2))
        self.assertEqual(self.last_delta()['moneyCR'], 7500)
        saved = self.state()
        self.assertEqual(saved['storage'][CAMOUFLAGE], initial + 1)
        self.assertEqual(saved['storage'][ZULU], self.initial['storage'][ZULU] + 4)
        self.assertEqual(saved['wallet']['credits'], self.initial['wallet']['credits'] - 15000)
        self.assertEqual(saved['wallet']['gold'], self.initial['wallet']['gold'] - 32)
        self.assertEqual(len(self.events), 3)

    def test_invalid_quantity_and_insufficient_inventory_do_not_charge(self):
        before = self.state()
        for page, key, count in (('armory', CAMOUFLAGE, 0), ('armory', CAMOUFLAGE, 101),
                                 ('inventory', CAMOUFLAGE, 21), ('armory', 201, 2),
                                 ('shop', ISHIZUCHI, 2)):
            result = self.page(page, form=self.form(page), item=key, amount=count)
            self.assertIn(u'无法完成', result)
            self.assertEqual(self.state(), before)
        self.assertEqual(self.events, [])

    def test_empty_wallet_and_sale_of_last_units(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                state = port_store.read(db)
                state['wallet'].update(gold=0, credits=0, steel=0)
                port_store.save(db, state)
        finally:
            db.close()
        before = self.state()
        for page, item in (('shop', ISHIZUCHI), ('armory', 201), ('armory', CAMOUFLAGE)):
            self.assertIn(u'无法完成', self.page(page, form=self.form(page), item=item))
            self.assertEqual(self.state(), before)
        self.assertEqual(self.events, [])
        balance = before['storage'][CAMOUFLAGE]
        result = self.page('inventory', form=self.form('inventory'), item=CAMOUFLAGE, amount=balance)
        self.assertIn(u'已出售', result)
        self.assertNotIn('data-id="%d"' % CAMOUFLAGE, result)
        self.assertEqual(self.last_delta()['storage'][CAMOUFLAGE], 0)
        self.assertEqual(self.state()['wallet']['credits'], 3750 * balance)
        self.assertEqual(self.state()['storage'].get(CAMOUFLAGE, 0), 0)

    def test_chinese_clan_and_oil_donation(self):
        name, about = u'远洋舰队', u'本地测试军团'
        result = self.page('roster', form=self.form('roster'), action='create',
                           name=name, tag='Sea1', about=about)
        self.assertIn(name, result)
        self.assertIn('[SEA1]', result)
        self.assertIn(about, self.page('roster/base'))
        self.page('roster', form=self.form('roster'), action='donate', oil=100)
        saved = port_store.load_profile(self.path, self.prefs)
        self.assertEqual(saved['localClan']['name'].decode('utf-8'), name)
        self.assertEqual(saved['localClan']['oil'], 100)
        self.assertEqual(saved['wallet']['credits'], self.initial['wallet']['credits'] - 10000)
        self.assertEqual(self.last_delta()['moneyCR'], -10000)


if __name__ == '__main__':
    unittest.main()
