# coding: utf-8
"""Persist settings for this local profile and validate the offline editor."""
from __future__ import unicode_literals

import re

import port_ships
from arena_effects import CATALOG, PLAYER_MAIN_DISPERSION


CURRENCIES = (('credits','银币'), ('gold','金币'), ('freeXP','全局经验'),
              ('eliteXP','精英指挥官经验'), ('coal','煤炭'), ('steel','钢铁'))
MAX_BALANCE = 0x7fffffff
DEFAULT_DISPERSION = int(PLAYER_MAIN_DISPERSION*100)
MAX_DISPERSION = 300
DISPERSION_STYLES = (('lesta', '莱斯塔'), ('wargaming', 'Wargaming'),
                     ('wargaming2', 'Wargaming（两次）'))
DEFAULT_DISPERSION_STYLE = 'lesta'
ARMOR_STYLES = (('stock', '原版'), ('wiki', '按 Wiki 修正'))
DEFAULT_ARMOR_STYLE = 'stock'
AI_AA_LEVELS = ((1, '很弱', .25), (2, '较弱', .5), (3, '标准', 1.),
                (4, '较强', 1.5), (5, '很强', 2.))
DEFAULT_AI_AA_LEVEL = 3
CARRIER_DISRUPT_LEVELS = (0, 50, 100)
_INTEGER = re.compile(r'^[0-9]{1,10}\Z')
PLAYER_NAME_MAX = 24
PLAYER_NAME_GUIDE = '请输入 2–24 个字符，可用中文、字母、数字、空格、下划线和连字符。'


def _field(params, name):
    values = params.get(name, [])
    if len(values) != 1:
        raise ValueError('Missing or repeated field')
    return values[0]


def _integer(params, name, maximum):
    value = _field(params, name)
    if not _INTEGER.match(value) or int(value) > maximum:
        raise ValueError('Invalid amount')
    return int(value)


def dispersion_overrides(state):
    # Old percentages scaled a fixed pattern. They cannot be applied to
    # a per-mount ellipse. Keep existing profiles unchanged on load.
    return state.get('shellDispersion', {}) if state.get('shellDispersionVersion')==2 else {}


def dispersion(state, sid):
    return dispersion_overrides(state).get(sid, DEFAULT_DISPERSION)


def dispersion_style(state):
    key = state.get('dispersionStyle', DEFAULT_DISPERSION_STYLE)
    if key not in dict(DISPERSION_STYLES):
        raise ValueError('Unknown dispersion style')
    return key


def armor_style(state):
    key = state.get('armorStyle', DEFAULT_ARMOR_STYLE)
    if key not in dict(ARMOR_STYLES):
        raise ValueError('Unknown armor style')
    return key


def ai_aa_level(state):
    level = state.get('aiAntiAirLevel')
    return level if type(level) in (int, long) and 1 <= level <= len(AI_AA_LEVELS) else DEFAULT_AI_AA_LEVEL


def ai_aa_multiplier(state):
    return AI_AA_LEVELS[ai_aa_level(state)-1][2]


def carrier_aim(state):
    """(auto attacks use manual spread, enemy-AA spread factor 0..1, spread multiplier)."""
    cfg = state.get('carrierAim') or {}
    disrupt = cfg.get('disrupt', 100)
    spread = cfg.get('spread', 100)
    return (bool(cfg.get('auto')),
            (disrupt if disrupt in CARRIER_DISRUPT_LEVELS else 100) / 100.,
            (spread if type(spread) in (int, long) and 0 <= spread <= MAX_DISPERSION else 100) / 100.)


def has_main_battery(sid, ship):
    modules = port_ships._installed(ship, b'')
    return str(modules.get('_Artillery')) in CATALOG['ships'].get(str(sid), {}).get(str(modules.get('_Hull')), {})


def apply(state, params):
    operation = _field(params, 'operation')
    if operation == 'playerName':
        name = _field(params, 'name').decode('utf-8').strip()
        if not 2 <= len(name) <= PLAYER_NAME_MAX or not any(char.isalnum() for char in name) or any(
                not char.isalnum() and char not in ' _-' for char in name):
            raise ValueError(PLAYER_NAME_GUIDE)
        state['playerName'] = name
        return '玩家名字已保存。港口立即更新，下场战斗使用新名字。'
    if operation == 'currency':
        key = _field(params, 'currency')
        if key not in dict(CURRENCIES):
            raise ValueError('Unknown currency')
        state['wallet'][key] = _integer(params, 'amount', MAX_BALANCE)
        return '余额已保存。'
    if operation == 'aiAA':
        level = _integer(params, 'level', len(AI_AA_LEVELS))
        if level < 1:
            raise ValueError('Invalid AI anti-air level')
        state['aiAntiAirLevel'] = level
        return '电脑舰防空火力已保存，下次出战生效。'
    if operation == 'carrierAim':
        disrupt = _integer(params, 'disrupt', 100)
        if disrupt not in CARRIER_DISRUPT_LEVELS:
            raise ValueError('Invalid disruption level')
        auto = 'auto' in params and _field(params, 'auto') == '1'
        state['carrierAim'] = dict(auto=auto, disrupt=disrupt,
                                   spread=_integer(params, 'spread', MAX_DISPERSION))
        return '航母投放设置已保存，下次出战生效。'
    if operation == 'dispersionStyle':
        key = _field(params, 'style')
        if key not in dict(DISPERSION_STYLES):
            raise ValueError('Unknown dispersion style')
        if key == DEFAULT_DISPERSION_STYLE:
            state.pop('dispersionStyle', None)
        else:
            state['dispersionStyle'] = key
        return '散布风格已保存，下次出战生效。'
    if operation == 'armorStyle':
        key = _field(params, 'style')
        if key not in dict(ARMOR_STYLES):
            raise ValueError('Unknown armor style')
        if key == DEFAULT_ARMOR_STYLE:
            state.pop('armorStyle', None)
        else:
            state['armorStyle'] = key
        return '穿甲结算风格已保存，下次出战生效。'

    sid = _integer(params, 'ship', 0xffffffff)
    ship = port_ships.SHIPS.get(sid)
    if not ship:
        raise ValueError('Unknown ship')
    if operation == 'research':
        port_ships.unlock_branch(state, sid)
        if sid in port_ships.SUPERSHIPS:
            return '已研发超级战舰。请打开「XI 级超级战舰」购买入港。'
        if str(sid) in port_ships.PACKAGE.get('port', {}):
            return '已研发所选战舰和可用前置舰船。请在离线科技树购买入港。'
        return '已研发所选战舰和前置舰船。购买仍在原生科技树完成。'
    if operation == 'dispersion':
        if not has_main_battery(sid, ship):
            raise ValueError('Ship has no supported main battery')
        amount = _integer(params, 'percent', MAX_DISPERSION)
        if state.get('shellDispersionVersion') != 2:
            state.pop('shellDispersion', None)
            state['shellDispersionVersion'] = 2
        if amount == DEFAULT_DISPERSION:
            changes = state.get('shellDispersion', {})
            changes.pop(sid, None)
            if not changes:
                state.pop('shellDispersion', None)
        else:
            state.setdefault('shellDispersion', {})[sid] = amount
        return '散布设置已保存，下次出战生效。'
    raise ValueError('Unknown operation')
