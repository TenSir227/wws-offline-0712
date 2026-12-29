# coding: utf-8
"""Views for the local 1219756 store, arsenal, inventory and clan."""
from __future__ import unicode_literals
import cgi,os,re
from native_bootstrap import ROOT, player_name
import port_art,port_clan,port_arsenal,port_items,port_ships,port_crew

LABEL={'Ship':'战舰','Skin':'永久涂装','Camouflage':'涂装','Flags':'信号旗','Ability':'消耗品',
       'Ensign':'旗帜','Modernization':'升级品','Battleship':'战列舰','Cruiser':'巡洋舰',
       'AirCarrier':'航空母舰','Destroyer':'驱逐舰','Premium':'高级账号','Slot':'船位'}
MONEY={'gold':'金币','credits':'银币','coal':'煤炭','steel':'钢铁','freeXP':'全局经验','barCapacity':'空船位'}
RANK=('','I','II','III','IV','V','VI','VII','VIII','IX','X','XI')

def text(key):
    from port_web import TEXTS
    value=TEXTS.ugettext(key.encode('ascii'))
    if isinstance(value,str):value=value.decode('utf-8','replace')
    if value==key:return ''
    return re.sub('<[^>]*>','',value).replace('&nbsp;',' ').strip()

def describe(data):
    if 'species' in data:return text('IDS_'+data['index']+'_DESCR')
    key=data['name'].upper()
    return text('IDS_DESC_'+key) or text('IDS_DOCK_CONSUME_DESCRIPTION_'+key) or text('IDS_'+key+'_DESCRIPTION')

def ship_info(sid):
    from port_web import NATIONS
    s=port_ships.SHIPS[sid]
    level=s['level']
    if sid in port_ships.SUPERSHIPS and s['nation']=='Poland':
        return 'XI　欧洲　'+LABEL[s['species']]
    return '%s　%s　%s'%(RANK[level] if 1<=level<len(RANK) else str(level),
                        NATIONS.get(s['nation'],s['nation']),LABEL.get(s['species'],s['species']))

def image(sid=0,item=0):
    s=port_ships.SHIPS.get(sid)
    if s:
        flag='<img class="flag" src="/art/n%s.png" alt="">'%s['nation']
        art_path='/art/s%d.png'%sid
        if art_path not in port_art.ART:
            from port_tech_tree import GOLD_TARGETS, SHIPS_1511
            source=SHIPS_1511.get(s['index']) or GOLD_TARGETS.get(s['index'], {})
            original=source.get('historical')
            art_path='/art/s%d.png'%original if original else ''
        boat='<img class="boat" src="%s" alt="">'%art_path if art_path else ''
        if item:boat+='<img class="finish" src="/art/i%d.png" alt="">'%item
        return '<div class="art">'+flag+boat+'</div>'
    return '<div class="art"><img class="item" src="/art/i%d.png" alt=""></div>'%item

def money(key,n):
    art='freexp' if key=='freeXP' else key
    return '<span class="price %s"><img src="/art/%s.png" alt="">%s <small>%s</small></span>'%(key,art,format(n,','),MONEY[key])

def cards(state,page):
    from port_web import title,offers
    wallet=state['wallet']
    if page=='armory':
        ranks={'Ship':0,'Skin':1,'Camouflage':2,'Flags':3,'Modernization':4}
        for offer in sorted(port_arsenal.offers(state),key=lambda o:(ranks[o['kind']],o['id'])):
            k=offer['kind']
            sid=offer['item'] if k=='Ship' else offer['ship']
            item=offer['item'] if k!='Ship' else 0
            label='已拥有' if offer['owned'] else '需要战舰' if offer['requiresShip'] else '兑换'
            if offer['owned'] and k not in ('Skin','Ship'):label='已兑换'
            info=ship_info(sid) if sid else LABEL[k]+'　× '+str(offer['count'])
            name=cgi.escape(offer['name'],quote=True)
            note='含船位、永久涂装和 3 技能点指挥官' if k=='Ship' else '每个账号限兑一次'
            if k=='Skin':note='适用战舰　'+title(port_ships.SHIPS[sid])
            yield dict(key=offer['id'],name=name,kind=k,sid=sid,item=item,group='bundle',info=info,
                       price=offer['price'],currency=offer['currency'],label=label,note=note,maximum=1,
                       desc=offer['description'])
    if page=='profile':
        for sid,v in state['ships']:
            if not v[0]:continue
            ship=port_ships.SHIPS[sid]
            points=next((str(r[4]-1) for r in state['crews'][1] if state['crews'][2][0].get(r[0])==sid),None)
            crew='指挥官　'+points+' 点' if points is not None else '未分配指挥官'
            yield dict(key=sid,name=title(ship),kind=ship['species'],sid=sid,item=0,group='fleet',
                    info=ship_info(sid),price=0,currency='credits',label='查看',
                    note=ship['index']+'　'+crew,maximum=0,desc=describe(ship))
        return
    for key,caption,name,price,currency,label in offers(state,page):
        if page=='shop':
            ship=port_ships.SHIPS[key]
            note='已在港口' if label=='已入港' else '含永久涂装　占用 1 个空位'
            from port_tech_tree import GOLD_TARGETS, SUPPLEMENTAL
            code=ship['index']
            if str(key) in SUPPLEMENTAL:
                name+=' · 新版编号'
            elif any(g.get('historical')==key and str(g['id']) in SUPPLEMENTAL for g in GOLD_TARGETS.values()):
                name+=' · 原版编号'
            note=code+'　'+note
            if key in port_ships.AZUR_CREWS:
                delivered = key in state.get('azurDelivered', ())
                note = code+'　联动永久涂装 · '+('舰长已领取' if delivered else '首购送同名舰长')
                detail = ('已领取的舰长不会重复发放。' if delivered else '首次购舰附带同名 0 点舰长。')
                detail += '含角色语音，部分旧版事件沿用默认语音。采用 0.7.12 舰体及适配的联动涂装。占用 1 个船位。'
            elif str(key) in SUPPLEMENTAL and GOLD_TARGETS.get(ship['index'], {}).get('historical'):
                note += ' · 沿用 0.7.12 舰体与涂装，15.11 专属涂装待接入'
            if not state['slots'] and label=='购买':label='缺少船位'
            yield dict(key=key,name=name,kind=ship['species'],sid=key,item=0,group='premium',
                info=ship_info(key),price=price,currency='gold',label=label,note=note,maximum=1,
                desc=(detail+' '+describe(ship)) if key in port_ships.AZUR_CREWS else describe(ship))
        else:
            data=port_items.ITEMS[key]
            stock=state['storage'].get(key,0)
            k=data['kind']
            maximum=min(stock,100) if page=='inventory' else 100
            note='库存　'+format(stock,',')
            detail=LABEL[k]
            if k=='Modernization':detail+='　槽位 '+str(data['slot']+1)
            yield dict(key=key,name=name,kind=k,sid=0,item=key,group='supply',
                info=detail,price=price,currency='gold' if currency=='金币' else 'credits',
                label=label.split(' ')[0],note=note,maximum=maximum,desc=describe(data))

def tile(data):
    s=port_ships.SHIPS.get(data['sid'],{})
    kind=data['kind']
    offer=data['label'] in ('购买','出售','兑换')
    key=data['key']
    group=data['group']
    disabled='' if offer else ' owned'
    price=money(data['currency'],data['price']) if data['price'] else ''
    return ('''<article class="tile%s" data-id="%d" data-group="%s" data-kind="%s"
         data-nation="%s" data-level="%s" data-price="%s" data-limit="%d" data-buy="%d" data-locate="%d">
         <div class="cap">%s</div>%s
         <div class="tileName">%s</div><div class="note">%s</div>
         <div class="bottom">%s<span class="action">%s</span></div>
         <div class="description">%s</div></article>'''%(
            disabled,key,group,kind,s.get('nation',''),s.get('level',''),data['price'],data['maximum'],int(offer),
            int(group=='premium' and data['label']=='已入港'),
            data['info'],image(data['sid'],data['item']),data['name'],data['note'],price,data['label'],
            cgi.escape(data['desc'],quote=True)))

def catalog(state,page,nonce):
    from port_web import NATIONS
    entries=list(cards(state,page))
    armory=page=='armory'
    sidebar=['<aside class="categories">']
    def category(group,kind,label,active=False):
        count=sum((r['group']==group or not group) and (r['kind']==kind or not kind) for r in entries)
        if count:sidebar.append('<button type="button" data-group="%s" data-kind="%s" class="%s"><span>%d</span>%s</button>'%
                          (group,kind,'active' if active else '',count,label))
    if armory:
        sidebar.append('<h4>兵工厂</h4>')
        for kind in ('Ship','Skin','Modernization','Flags','Camouflage'):
            category('bundle',kind,LABEL[kind],kind=='Ship')
        sidebar.append('<h4>常规补给</h4>')
    else:
        sidebar.append('<h4>'+{'shop':'高级商店','profile':'我的舰队','inventory':'仓库'}[page]+'</h4>')
        category('','','全部',True)
    if page in ('shop','profile'):
        for k in ('AirCarrier','Battleship','Cruiser','Destroyer'):category('',k,LABEL[k])
        if page=='profile':
            sidebar.append('<a class="results-link" href="/results">近期战绩<span>›</span></a>')
    else:
        for k in ('Modernization','Ability','Flags','Camouflage','Ensign'):category('supply',k,LABEL[k])
    hints={'shop':'消耗本机金币<br>不涉及现金支付','inventory':'出售按半价结算<br>已安装物品需先拆卸',
           'profile':'舰队数据来自当前存档','armory':'煤炭与钢铁为离线测试价<br>礼包每项限兑一次'}
    if page=='profile':
        capacity,rows,(assigned,basket)=state['crews']
        free=capacity-port_crew.reserve_count(rows,assigned,basket)
        sidebar.append('<small>剩余船位 %d<br>预备队空位 %d / %d</small>'%(state['slots'],free,capacity))
    sidebar.append('<small>'+hints[page]+'</small></aside>')
    bar=['<div class="filters"><b id="heading"></b>']
    if page in ('shop','armory','profile'):
        nations=sorted({port_ships.SHIPS[r['sid']]['nation'] for r in entries if r['sid']})
        bar.append('<select id="nation"><option value="">全部国家</option>')
        bar.extend('<option value="%s">%s</option>'%(n,NATIONS.get(n,n)) for n in nations)
        bar.append('</select><select id="level"><option value="">全部等级</option>')
        bar.extend('<option value="%d">%s</option>'%(n,RANK[n]) for n in range(1,12))
        bar.append('</select>')
    search='搜索名称或编号' if page in ('profile','shop') else '搜索名称'
    bar.append('''<input type="search" id="search" placeholder="%s" autocomplete="off"><button id="reset">重置</button>
    <span id="found"></span></div>'''%search)
    return (''.join(sidebar)+'<div class="products">'+''.join(bar)+'<div id="grid">'+''.join(tile(v) for v in entries)+
        '''<div id="empty">没有符合条件的物品</div></div></div>
        <div id="modal" style="display:none"><div id="detail">
        <button class="back" type="button" onclick="hideDetail()">×</button>
        <div id="preview"></div><div id="info"></div><h2 id="name"></h2>
        <div id="desc"></div><div class="fine" id="note"></div>
        <form method="post" action="/%s" id="order">
        <input type="hidden" name="form" value="%s"><input type="hidden" name="item" id="key">
        <input type="hidden" id="shop-operation" name="operation" value="buy" disabled>
        <label id="units">数量 <input type="number" id="amount" name="amount" min="1" value="1" required></label>
        <span id="total"></span><button id="buy" type="submit"></button>
        <button type="button" onclick="hideDetail()">返回</button></form></div></div>
        <script src="/port.js"></script>'''%(page,nonce))

def results_page(state):
    """The summary and the native-style log cover the same rolling window."""
    import arena_results
    from port_web import title
    history=state.get('arenaHistory',[])
    sid=history[0]['sid'] if history else state['activeShip']
    label='最近出战' if history else '当前战舰'
    games=[r for r in history if r['outcome']!='left']
    totals=[('已结算',len(games)),('胜场',sum(r['outcome']=='win' for r in games)),
            ('击沉',sum(r['kills'] for r in games)),('战舰经验',sum(r['xp'] for r in games)),
            ('银币',sum(r['credits'] for r in games))]
    metrics=''.join('<div><small>{}</small><b>{:,}</b></div>'.format(k,v) for k,v in totals)
    return ('''<div class="logbook"><div class="log-summary">
        <div class="last-ship">{}<div><small>{}</small><b>{}</b></div></div>
        <div class="log-stats">{}</div></div>{}
        <p class="log-caption">统计范围为最近 {} 局。提前离开只保留记录，不计入上方统计，也不会获得奖励或推进任务。</p>
        </div>'''.format(image(sid),label,title(port_ships.SHIPS[sid]),metrics,
                         arena_results.render(state),arena_results.HISTORY))


def settings_page(state,nonce):
    from port_modifiers import (AI_AA_LEVELS, ARMOR_STYLES, CARRIER_DISRUPT_LEVELS, CURRENCIES, MAX_BALANCE,
                                MAX_DISPERSION, PLAYER_NAME_MAX, DISPERSION_STYLES, ai_aa_level,
                                armor_style, carrier_aim, dispersion, dispersion_overrides,
                                dispersion_style, has_main_battery)
    from port_web import title

    ships = sorted(port_ships.SHIPS.items(), key=lambda pair: (pair[1]['nation'],pair[1]['level'],pair[1]['index']))
    wallet = state['wallet']

    def form(operation):
        return ('<form method="post" action="/settings"><input type="hidden" name="form" value="%s">'
                '<input type="hidden" name="operation" value="%s">')%(nonce,operation)

    def ship_options(tree_only):
        rows=[]
        for sid,ship in ships:
            if tree_only and ship['group'] not in port_ships.TREE_GROUPS:
                continue
            if not tree_only and not has_main_battery(sid,ship):
                continue
            attributes=' data-percent="%d"'%dispersion(state,sid) if not tree_only else ''
            if sid==state['activeShip']:
                attributes+=' selected'
            rows.append('<option value="%d"%s>%s · %s</option>'%(sid,attributes,title(ship),ship_info(sid)))
        return ''.join(rows)

    currency_options=''.join('<option value="%s">%s · %s</option>'%(key,label,format(wallet.get(key,0),','))
                             for key,label in CURRENCIES)
    overrides=''.join('<li>%s · %d%%</li>'%(title(ship),dispersion(state,sid))
                      for sid,ship in ships if sid in dispersion_overrides(state))
    aa_options=''.join('<option value="%d"%s>%s · %d%%</option>' % (
                       level,' selected' if level==ai_aa_level(state) else '',label,int(factor*100))
                       for level,label,factor in AI_AA_LEVELS)
    style_options=''.join('<option value="%s"%s>%s</option>' % (
                          key,' selected' if key==dispersion_style(state) else '',label)
                          for key,label in DISPERSION_STYLES)
    armor_options=''.join('<option value="%s"%s>%s</option>' % (
                          key,' selected' if key==armor_style(state) else '',label)
                          for key,label in ARMOR_STYLES)
    aim_auto,aim_disrupt,aim_scale = carrier_aim(state)
    disrupt_options=''.join('<option value="%d"%s>%d%%</option>' % (
                            v,' selected' if int(round(aim_disrupt*100))==v else '',v)
                            for v in CARRIER_DISRUPT_LEVELS)
    carrier_preview=''
    active_sid=state.get('activeShip')
    active_ship=port_ships.SHIPS.get(active_sid)
    if active_ship and active_ship.get('species')=='AirCarrier':
        try:
            import arena_air
            from arena_ballistics import METRES_PER_UNIT
            spec=arena_air.CATALOG.get(str(active_sid)) or {}
            rows_html,seen=[],set()
            for _,meta in sorted(spec.get('icons',{}).items()):
                kind,plane_id=meta[0],str(meta[1])
                if kind not in ('Bomber','Dive'):
                    continue
                params=arena_air.FLIGHT_DATA.get('planes',{}).get(plane_id)
                if not params:
                    continue
                auto_r=arena_air.drop_readout(params,1 if aim_auto else 0,False,aim_disrupt,aim_scale,METRES_PER_UNIT)
                man_r=arena_air.drop_readout(params,1,False,aim_disrupt,aim_scale,METRES_PER_UNIT)
                dis_r=arena_air.drop_readout(params,1,True,aim_disrupt,aim_scale,METRES_PER_UNIT)
                if kind=='Bomber':
                    row=('<tr><td>鱼雷机</td><td>%.1f 秒（约 %.0f m / %.0f 节）</td><td>%.0f m</td><td>%.0f m</td><td>%.0f m</td></tr>' % (
                        auto_r['arming_s'],auto_r['arming_m'],auto_r['speed_kt'],
                        auto_r['spread_m'],man_r['spread_m'],dis_r['spread_m']))
                else:
                    row=('<tr><td>俯冲轰炸</td><td>-</td><td>%.0f × %.0f m</td><td>%.0f × %.0f m</td><td>%.0f × %.0f m</td></tr>' % (
                        auto_r['width_m'],auto_r['length_m'],man_r['width_m'],man_r['length_m'],
                        dis_r['width_m'],dis_r['length_m']))
                if row not in seen:
                    seen.add(row)
                    rows_html.append(row)
            if rows_html:
                carrier_preview=('<table><thead><tr><th>机种</th><th>鱼雷上浮</th><th>自动散布</th>'
                                 '<th>手投散布</th><th>干扰手投</th></tr></thead><tbody>%s</tbody></table>' % ''.join(rows_html))
        except Exception:
            carrier_preview=''
    if not carrier_preview:
        carrier_preview='<p>当前选中的战舰不是航母；切到航母后打开本页，可查看各机种鱼雷上浮时间和炸弹散布估算。</p>'
    carrier_html=('<h3 id="carrier-aim">航母投放与瞄准</h3>'
                  '<p>修改仅影响玩家自己的航母，下次出战生效。通知客户端的手动/干扰状态与服务端实际落点保持一致。</p>%s'
                  '<label><input type="checkbox" name="auto" value="1"%s> 自动攻击使用手投散布</label>'
                  '<label>防空/缠斗干扰 <select name="disrupt">%s</select></label>'
                  '<label>散布倍率（%%） <input name="spread" type="number" min="0" max="%d" value="%d" required></label>'
                  '<button type="submit">保存航母设置</button></form>%s') % (
                      form('carrierAim'),' checked' if aim_auto else '',disrupt_options,
                      MAX_DISPERSION,int(round(aim_scale*100)),carrier_preview)
    return ('''<section class="guideText localSettings"><h1>设置</h1><h2>玩家资料</h2>%s
        <label>玩家名字 <input name="name" value="%s" minlength="2" maxlength="%d" required></label>
        <button type="submit">保存名字</button></form><h2>内置修改器</h2>
        <p>修改仅写入当前离线存档。</p><h3>货币与经验</h3>%s
        <label>项目 <select name="currency">%s</select></label>
        <label>新余额 <input name="amount" type="number" min="0" max="%d" required></label>
        <button type="submit">保存余额</button></form>
        <h3>XI 级超级战舰</h3><p><a href="/tech-tree#superships">查看超级战舰，研发或购买入港</a>。也可在下方选择 XI 级舰船直接研发。</p>
        <h3>科技树研发</h3><p>研发所选战舰及其前置路线，保留舰船购买流程。</p>%s
        <label>战舰 <select name="ship">%s</select></label><button type="submit">研发舰船</button></form>
        <h3>主炮炮弹散布</h3><p>默认 100%% 使用本舰原版散布参数，随射程、火控、升级品和战斗指令变化。0%% 让齐射集中到同一落点。按舰船保存，下次出战生效。</p>%s
        <label>战舰 <select id="dispersion-ship" name="ship">%s</select></label>
        <label>散布倍率（%%） <input id="dispersion-percent" name="percent" type="number" min="0" max="%d" value="%d" required></label>
        <button type="submit">保存散布</button></form>%s
        <h4>散布风格</h4><p>选择散布风格，按存档保存，下次出战生效。莱斯塔保持现有单次结算；Wargaming 在锁定目标时把升级品与战斗指令的散布修正结算三次，Wargaming（两次）改结算两次；两者未锁定、电脑舰和副炮仍按一次。与上方散布倍率互不影响。</p>%s
        <label>散布风格 <select name="style">%s</select></label>
        <button type="submit">保存散布风格</button></form>
        <h4>穿甲结算</h4><p>选择 AP 穿甲与引信结算风格，按存档保存，下次出战生效。原版保持现有实现；按 Wiki 修正按官方规则结算引信触发、穿甲后跳弹与过穿。</p>%s
        <label>穿甲结算风格 <select name="style">%s</select></label>
        <button type="submit">保存穿甲结算风格</button></form>
        <h3>电脑舰防空火力</h3><p>适用于敌我电脑舰，下次出战生效。</p>%s
        <label>强度 <select name="level">%s</select></label>
        <button type="submit">保存防空火力</button></form>%s
        <h3 id="rts-controls">航母 RTS 操作指南</h3>
        <dl>
          <dt>选舰与中队</dt><dd><kbd>1</kbd> 选母舰，<kbd>2</kbd> 起的数字键按底栏选择中队，按住 <kbd>Shift</kbd> 加选。</dd>
          <dt>起飞与返航</dt><dd>选中中队后按 <kbd>F</kbd> 起飞。中队在空中时按 <kbd>F</kbd> 返航，降落并补给后可再次起飞。</dd>
          <dt>自动攻击与护航</dt><dd>选中中队后左键点敌舰或敌机下达攻击。战斗机可点友军中队跟随护航。</dd>
          <dt>手动投弹与扫射</dt><dd>选中支持手动攻击的中队，按住 <kbd>Alt</kbd> 在水面左键指定攻击点。轰炸机投弹或投雷，战斗机沿条形区域扫射。进场锁定前可拖动攻击标记的方向手柄。</dd>
          <dt>航点编辑</dt><dd>左键下达移动命令，<kbd>Shift</kbd> 加左键追加航点。按住 <kbd>Alt</kbd> 拖动普通航点，右键点击选中中队的航点可删除该点。</dd>
          <dt>普通视角与战术地图</dt><dd>普通航母视角可直接操作中队。<kbd>M</kbd> 切换全屏战术地图，选中中队时可继续下令，选中母舰时可设置自动驾驶航线。</dd>
        </dl></section><script src="/port.js"></script>'''%(
        form('playerName'),cgi.escape(player_name(state),quote=True),PLAYER_NAME_MAX,
        form('currency'),currency_options,MAX_BALANCE,form('research'),ship_options(True),
        form('dispersion'),ship_options(False),MAX_DISPERSION,dispersion(state,state['activeShip']),
        '<h4>已修改舰船</h4><ul>'+overrides+'</ul>' if overrides else '',form('dispersionStyle'),style_options,form('armorStyle'),armor_options,form('aiAA'),aa_options,carrier_html))


def render(state,page,nonce,message=''):
    from port_web import PAGES
    w=state['wallet']
    files=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>'+PAGES[page]+
           '</title><link rel="stylesheet" href="/port.css"></head><body class="'+page+'"><header><nav>']
    # The native Clans tab owns a separate dock panel under the navigation
    # strip. Keep the clan workflow inside it. General CEF uses a full window.
    for k in (('roster',) if page=='roster' else ('armory','shop','inventory','profile','results','guide','settings')):
        label='舰队' if k=='profile' else PAGES[k]
        files.append('<a href="/%s" class="%s">%s</a>'%(k,'selected' if page==k else '',label))
    if page=='roster':
        files.append('<span class="base-title">海军基地</span>')
    resources={'armory':('coal','steel','freeXP','gold','credits'),'roster':('coal','steel','credits'),
               'profile':('gold','credits','barCapacity')}.get(page,('gold','credits','barCapacity'))
    files.append('</nav><div class="wallet">')
    for key in resources:files.append(money(key,state['slots'] if key=='barCapacity' else w.get(key,0)))
    files.append('</div></header><main>')
    if message:files.append('<div id="message" onclick="this.style.display=\'none\'">'+message+'　×</div>')
    if page=='roster':files.append(port_clan.render(state,nonce))
    elif page=='results':files.append(results_page(state))
    elif page=='settings':files.append(settings_page(state,nonce))
    elif page=='tech-tree':
        from port_tech_tree import render as render_tech_tree
        files.append(render_tech_tree(state,nonce))
    elif page=='guide':
        files.append('''<section class="guideText"><h1>港口指南</h1><h3>战舰与指挥官</h3>
            <p>在科技树中右击战舰即可研发和购买。在配件页下方点选升级槽。已购的永久涂装可在外观页重新安装。点击指挥官头像可分配技能点。</p>
            <p><a href="/tech-tree">查看 15.11 科技线与 0.7.12 舰船对应关系</a></p>
            <h3>商店与兵工厂</h3><p>选择商品查看详情，确认后扣除本机货币。高级商店战舰占用空位，需另行招募指挥官。兵工厂战舰礼包自带船位和指挥官。
            常规补给入库后可到配件或外观页安装。</p><h3>近期战绩</h3>
            <p>从舰队页打开<a href="/results">近期战绩</a>，查看每局收入和本月任务进度。提前离开不结算奖励。</p>
            <h3>军团与基地</h3><p>创建本机军团，捐献银币获取石油，选择设施建设。每日基地补给在军团页领取。</p>
            <h3>离线设置</h3><p>打开<a href="/settings">设置</a>修改玩家名字，也可在港口按 F9。</p>
            <p>所有进度仅保存在这份离线档。按 Esc 返回港口。</p></section>''')
    else:files.append(catalog(state,page,nonce))
    if message:files.append('<script>setTimeout(function(){document.getElementById("message").style.display="none"},4500)</script>')
    return (''.join(files)+'</main></body></html>').encode('utf8')

