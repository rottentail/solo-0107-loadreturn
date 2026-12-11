"""周期截谱抽检续单：合并白班已签抽检单，按夜班名额排定可复读待检谱。

本模块只做纯编排，不触碰 HTTP 与留证：

- ``ticket`` 校验一张已签抽检单（申请号、班次、原件身份与覆盖周期）；
- ``request`` 校验本次续单申请（申请号与其申报的周期）；
- ``plan`` 解码当前谱与全部旧单，区分沿用、改谱失效、本次排检与欠验。

待检顺序：先排读数或载荷档改变的已检周期（改谱重检），再按本次申请号顺序
排从未检查的周期。重叠旧单允许覆盖同一周期，去重后夜班只按不同周期占名额。
"""
from dataclasses import replace
from hashlib import sha256
from . import rules
from .codec import decode, encode
from .cycles import selected
from .fault import Rejection
from .model import Record
from .rules import integer

# 覆盖单状态：沿用旧班实检 / 因改谱失效需重检 / 本次排不下仍欠验
CARRIED = 'carried'
SUPERSEDED = 'superseded'
OWED = 'owed'
# 待检周期来源：改谱重检 / 从未检查
RECHECK = 'recheck'
FRESH = 'fresh'

SHIFTS = ('day', 'night')
TICKET_FIELDS = ('application', 'shift', 'trace_id', 'original_id', 'cycles')
REQUEST_FIELDS = ('application', 'cycles')


def cycle_trace(record, cycle):
    """单个周期的读数指纹：用原样代编码该周期后的 SHA-256。

    整件读数指纹随任一周期改变而变化，无法单独证明某个周期是否改谱；逐周期
    指纹才能在续单中判断旧实检对该周期是否仍然同义、可沿用。
    """
    single = Record(record.fixture, record.interval_ms, (cycle,))
    return sha256(encode(single, 1)).hexdigest()


def application_text(value):
    if not isinstance(value, str) or not value or len(value) > 32:
        raise Rejection('application', '申请号须为 1 至 32 字符的文本', status=400)
    return value


def identity_text(value, label):
    if not isinstance(value, str) or len(value) != 64 or not value.isascii() or any(
            char not in '0123456789abcdef' for char in value):
        raise Rejection('identity', f'{label}应为 64 位小写十六进制', status=400)
    return value


def _cycle_entries(values, label):
    """抽检单周期条目：``{"ordinal": 整数, "trace_id": 64位十六进制}`` 严格上升。"""
    if not isinstance(values, list) or not values:
        raise Rejection('shape', f'{label}至少覆盖一个周期', status=400)
    entries = []
    previous = 0
    for item in values:
        if not isinstance(item, dict) or set(item) != {'ordinal', 'trace_id'}:
            raise Rejection('fields', f'{label}每个周期须含 ordinal 与 trace_id', status=400)
        ordinal = item['ordinal']
        if isinstance(ordinal, bool) or not isinstance(ordinal, int):
            raise Rejection('shape', f'{label}周期号须为整数', status=400)
        integer(ordinal, 1, 2**32 - 1, f'{label}周期号')
        if ordinal <= previous:
            raise Rejection('cycle_order', f'{label}周期号必须严格上升且不重复', status=400)
        previous = ordinal
        identity_text(item['trace_id'], '周期读数指纹')
        entries.append({'ordinal': ordinal, 'trace_id': item['trace_id']})
    return tuple(entries)


def ticket(value):
    """校验一张白班已签抽检单，返回规范化字典。"""
    if not isinstance(value, dict) or set(value) != set(TICKET_FIELDS):
        raise Rejection('fields', '抽检单须提供字段 ' + '、'.join(TICKET_FIELDS), status=400)
    application_text(value['application'])
    if value['shift'] not in SHIFTS:
        raise Rejection('shift', '班次只认 day 或 night', status=400)
    identity_text(value['trace_id'], '整件读数指纹')
    identity_text(value['original_id'], '原件指纹')
    entries = _cycle_entries(value['cycles'], '抽检单')
    return {'application': value['application'], 'shift': value['shift'],
            'trace_id': value['trace_id'], 'original_id': value['original_id'],
            'cycles': entries}


def _ordinal_list(values, label):
    if not isinstance(values, list) or not values:
        raise Rejection('shape', f'{label}至少覆盖一个周期', status=400)
    ordinals = []
    previous = 0
    for item in values:
        if isinstance(item, bool) or not isinstance(item, int):
            raise Rejection('shape', f'{label}周期号须为整数', status=400)
        ordinal = integer(item, 1, 2**32 - 1, f'{label}周期号')
        if ordinal <= previous:
            raise Rejection('cycle_order', f'{label}周期号必须严格上升且不重复', status=400)
        previous = ordinal
        ordinals.append(ordinal)
    return tuple(ordinals)


def request(value):
    """校验一张本次续单申请（申请号 + 申报周期），用于未检周期的申请号排序。"""
    if not isinstance(value, dict) or set(value) != set(REQUEST_FIELDS):
        raise Rejection('fields', '续单申请须提供字段 ' + '、'.join(REQUEST_FIELDS), status=400)
    application_text(value['application'])
    return {'application': value['application'],
            'cycles': _ordinal_list(value['cycles'], '续单申请')}


def _load_list(values, loader, label):
    if not isinstance(values, list) or not values:
        raise Rejection('shape', f'{label}至少一张', status=400)
    loaded = [loader(item) for item in values]
    applications = [item['application'] for item in loaded]
    if len(set(applications)) != len(applications):
        raise Rejection('application', f'{label}申请号不得重复', status=400)
    return loaded


def _inspected_index(tickets):
    """周期号 -> 覆盖它的抽检单列表（按提交顺序，允许重叠）。"""
    index = {}
    for sheet in tickets:
        for entry in sheet['cycles']:
            index.setdefault(entry['ordinal'], []).append(sheet)
    return index


def _classify(verified, tickets):
    """把当前谱的每个周期归入沿用、改谱失效重检或未检。"""
    inspected = _inspected_index(tickets)
    recheck, fresh, coverage = [], [], []
    for cycle in verified.record.cycles:
        sheets = inspected.get(cycle.ordinal)
        if not sheets:
            fresh.append(cycle.ordinal)
            continue
        current_trace = cycle_trace(verified.record, cycle)
        # 任一旧单对该周期留存的逐周期读数指纹与当前同义，则旧实检可沿用。
        synonymous = None
        for sheet in sheets:
            evidence = next(entry for entry in sheet['cycles']
                            if entry['ordinal'] == cycle.ordinal)
            if evidence['trace_id'] == current_trace:
                synonymous = (sheet, evidence['trace_id'])
                break
        if synonymous is not None:
            sheet, evidence_trace = synonymous
            coverage.append(_cover(cycle.ordinal, CARRIED, sheet, evidence_trace))
        else:
            # 所有旧实检对该周期的读数身份都与当前不同：换档或换读数使旧结果失效。
            stale = next(entry for entry in sheets[0]['cycles']
                         if entry['ordinal'] == cycle.ordinal)
            coverage.append(_cover(cycle.ordinal, SUPERSEDED, sheets[0], stale['trace_id']))
            recheck.append(cycle.ordinal)
    return recheck, fresh, coverage


def _cover(ordinal, status, sheet, cycle_trace_id):
    return {'ordinal': ordinal, 'status': status, 'application': sheet['application'],
            'shift': sheet['shift'], 'trace_id': sheet['trace_id'],
            'cycle_trace_id': cycle_trace_id, 'original_id': sheet['original_id']}


def _fresh_rank(requests, fresh):
    """未检周期按本次申请号顺序排名；未被任何申请申报的周期排到末尾，再按周期号。"""
    rank = {}
    position = 0
    for sheet in requests:
        for ordinal in sheet['cycles']:
            if ordinal in fresh and ordinal not in rank:
                rank[ordinal] = position
                position += 1
    fallback = position
    return {ordinal: rank.get(ordinal, fallback + ordinal) for ordinal in fresh}


def _missing_owed(tickets, present):
    """旧单覆盖、但当前谱已不存在的周期：无原件可验，列入欠验。"""
    rows = {}
    for sheet in tickets:
        for entry in sheet['cycles']:
            ordinal = entry['ordinal']
            if ordinal not in present:
                rows.setdefault(ordinal, _cover(ordinal, OWED, sheet, entry['trace_id']))
    return [rows[key] for key in sorted(rows)]


def plan(verified, tickets, requests, quota, version):
    """按夜班名额生成待检谱与接班覆盖单。

    ``verified`` 是当前续单原件的完整解码结果；``tickets`` 是白班已签抽检单；
    ``requests`` 是本次续单申请，决定未检周期的申请号顺序；``quota`` 是本班
    最多可检的不同周期数。返回复读后的待检成品与逐周期覆盖说明。
    """
    integer(quota, 1, 256, '夜班名额')
    rules.integer(version, 1, 2, '谱代')
    sheets = _load_list(tickets, ticket, '已签抽检单')
    applications = _load_list(requests, request, '续单申请')
    application_ids = {sheet['application'] for sheet in sheets}
    application_ids.update(item['application'] for item in applications)

    recheck, fresh, coverage = _classify(verified, sheets)
    present = {cycle.ordinal for cycle in verified.record.cycles}

    # 申报周期必须落在当前谱内，且未检周期才能作为本次新申请；重检周期不占申请。
    declared = []
    for item in applications:
        for ordinal in item['cycles']:
            if ordinal not in present:
                raise Rejection('unknown_cycle', '续单申请申报了当前谱没有的周期', status=422)
            if ordinal not in fresh:
                raise Rejection('already_inspected', '已检周期改由改谱重检排队，不能作为新申请', status=422)
            declared.append(ordinal)
    if set(declared) != set(fresh):
        raise Rejection('request_gap', '每个未检周期都须由一份续单申请申报', status=422)

    # 先改谱重检（保留当前谱周期顺序），未检周期再按申请号顺序。
    fresh_rank = _fresh_rank(applications, fresh)
    ordered = list(recheck) + sorted(fresh, key=lambda ordinal: (fresh_rank[ordinal], ordinal))
    chosen_ordinals = ordered[:quota]
    deferred = ordered[quota:]
    if not chosen_ordinals:
        raise Rejection('empty_plan', '没有需要排入夜班的周期', status=422)

    # 组装被点名的完整周期：保留原周期号，允许跨过已沿用或未排检的周期（非连续）。
    part = replace(verified.record, cycles=selected(verified.record, chosen_ordinals))
    artifact = decode(encode(part, version))

    chosen_set = set(chosen_ordinals)
    queue = [{'ordinal': ordinal,
              'source': RECHECK if ordinal in set(recheck) else FRESH}
             for ordinal in ordered if ordinal in chosen_set]

    owed = _missing_owed(sheets, present)
    known = {row['ordinal'] for row in owed}
    for ordinal in deferred:
        if ordinal not in known:
            owed.append({'ordinal': ordinal, 'status': OWED, 'application': None,
                         'shift': None, 'trace_id': None, 'cycle_trace_id': None,
                         'original_id': None})
            known.add(ordinal)

    return {'fixture': verified.record.fixture, 'interval_ms': verified.record.interval_ms,
            'quota': quota, 'allocated': len(chosen_ordinals), 'trace_id': verified.trace_id,
            'queue': queue, 'artifact': artifact, 'coverage': coverage, 'owed': owed,
            'applications': sorted(application_ids)}
