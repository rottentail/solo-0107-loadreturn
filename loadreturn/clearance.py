"""复测放行判读。

正式周期超差时，若同一台架、同一周期的复测原件经班长确认且按相同的回差、
回零差限差判读合格，可凭设备组发放的复测许可给该周期放行。许可只覆盖设备组
指定的一组周期，在同一张放行单上每张许可最多消费一次。先尽量多放行，数量
相同再按工单周期优先顺序（即原件周期号顺序）决定。正式谱本身合格的周期不需要
许可，也不参与许可配对。
"""
import re
from . import codec, forms, qualification
from .cycles import one
from .fault import Rejection
from .limits import MAX_PERMITS, MAX_PERMIT_SPAN, MAX_RETESTS
from .rules import integer

PERMIT_CODE = re.compile(r'[A-Z0-9][A-Z0-9-]{0,15}\Z', re.ASCII)


def work_order(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 32:
        raise Rejection('work_order', '工单号须为 1 至 32 个字符的文本', status=400)
    return value


def permit_code(value):
    if not isinstance(value, str) or not PERMIT_CODE.fullmatch(value):
        raise Rejection('permit_code', '许可号限 1 至 16 位大写字母、数字及短横线', status=400)
    return value


def _ordinals(value, label, cap):
    if not isinstance(value, list) or not 1 <= len(value) <= cap:
        raise Rejection('shape', f'{label}须为 1 至 {cap} 项的数组', status=400)
    result = []
    for item in value:
        result.append(integer(item, 1, 2**32 - 1, '许可周期号'))
    if len(set(result)) != len(result):
        raise Rejection('permit_duplicate', '同一张许可内的周期号不得重复', status=400)
    return result


def parse_permits(value, record):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PERMITS:
        raise Rejection('shape', f'许可须为 1 至 {MAX_PERMITS} 张的数组', status=400)
    known = {cycle.ordinal for cycle in record.cycles}
    permits = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {'permit_id', 'cycles'}:
            raise Rejection('shape', '每张许可须含许可号与周期号数组', status=400)
        code = permit_code(item['permit_id'])
        if code in seen:
            raise Rejection('permit_duplicate', '同一放行单上的许可号不得重复', status=400)
        seen.add(code)
        ordinals = _ordinals(item['cycles'], '许可周期', MAX_PERMIT_SPAN)
        unknown = [ordinal for ordinal in ordinals if ordinal not in known]
        if unknown:
            raise Rejection('unknown_cycle', '许可只能覆盖正式谱内存在的周期', status=422)
        permits.append({'permit_id': code, 'cycles': frozenset(ordinals)})
    return permits


def parse_retests(value, record, gap_limit, zero_limit):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_RETESTS:
        raise Rejection('shape', f'复测须为 1 至 {MAX_RETESTS} 份的数组', status=400)
    indexed = {cycle.ordinal: cycle for cycle in record.cycles}
    retests = {}
    for item in value:
        if not isinstance(item, dict) or set(item) != {'content', 'ordinal', 'confirmed'}:
            raise Rejection('shape', '每份复测须含原件、周期号及班长确认标记', status=400)
        ordinal = integer(item['ordinal'], 1, 2**32 - 1, '复测周期号')
        if ordinal in retests:
            raise Rejection('retest_duplicate', '同一周期在一张放行单上只能登记一份复测', status=400)
        if item['confirmed'] is not True:
            raise Rejection('unconfirmed', '复测放行须有班长确认', status=422)
        if ordinal not in indexed:
            raise Rejection('unknown_cycle', '复测周期在正式原件中不存在', status=422)
        verified = codec.decode(forms.blob(item['content']))
        if verified.record.fixture != record.fixture:
            raise Rejection('incompatible', '复测须与正式谱同台架', status=422)
        retest_cycle = one(verified.record, ordinal)
        check = qualification.cycle_verdict(retest_cycle, gap_limit, zero_limit)
        retests[ordinal] = {'permit': None, 'original_id': verified.raw_id,
                            'trace_id': verified.trace_id,
                            'fixture': verified.record.fixture,
                            'within_limit': not check['flags'], 'flags': check['flags']}
    return retests


def assign(failing, retests, permits):
    """在可放行超差周期与许可之间求最大配对。

    周期按工单优先顺序（原件周期号升序）处理，许可按许可号升序处理；
    Kuhn 增广保证放行数最大，且同数量时优先保住靠前周期。
    """
    eligible = [ordinal for ordinal in failing
                if ordinal in retests and retests[ordinal]['within_limit']]
    by_permit = {permit['permit_id']: [ordinal for ordinal in eligible
                                       if ordinal in permit['cycles']]
                 for permit in permits}
    owners = sorted(by_permit)
    match = {}

    def augment(ordinal, seen):
        for code in owners:
            if code in seen or ordinal not in by_permit[code]:
                continue
            seen.add(code)
            if code not in match or augment(match[code], seen):
                match[code] = ordinal
                return True
        return False

    for ordinal in eligible:
        augment(ordinal, set())
    return {ordinal: code for code, ordinal in match.items()}


def build_release(record, gap_limit, zero_limit, work, retest_input, permit_input):
    work_order(work)
    qualification.integer_limits(gap_limit, zero_limit)
    verdicts = [qualification.cycle_verdict(cycle, gap_limit, zero_limit)
                for cycle in record.cycles]
    failing = [verdict['ordinal'] for verdict in verdicts if verdict['flags']]
    retests = parse_retests(retest_input, record, gap_limit, zero_limit)
    permits = parse_permits(permit_input, record)
    paired = assign(failing, retests, permits)
    for ordinal, code in paired.items():
        retests[ordinal]['permit'] = code

    spent = set(paired.values())
    dispositions = []
    for verdict in verdicts:
        ordinal = verdict['ordinal']
        if not verdict['flags']:
            status, reason, code = 'released', 'formal', None
        elif ordinal in paired:
            status, reason, code = 'released', 'retest', paired[ordinal]
        elif ordinal not in retests:
            status, reason, code = 'held', 'missing_retest', None
        elif not retests[ordinal]['within_limit']:
            status, reason, code = 'held', 'retest_outside', None
        else:
            status, reason, code = 'held', 'no_permit', None
        dispositions.append({'ordinal': ordinal, 'status': status, 'reason': reason,
                             'permit_id': code, 'flags': verdict['flags'],
                             'peak_gap': verdict['peak_gap'], 'zero_delta': verdict['zero_delta'],
                             'peak_load': verdict['peak_load']})

    ledger = []
    for permit in permits:
        code = permit['permit_id']
        ledger.append({'permit_id': code, 'consumed': code in spent,
                       'remaining': 0 if code in spent else 1,
                       'covers': sorted(permit['cycles'])})
    return {
        'work_order': work,
        'accepted': all(item['status'] == 'released' for item in dispositions),
        'released_cycles': [item['ordinal'] for item in dispositions if item['status'] == 'released'],
        'held_cycles': [item['ordinal'] for item in dispositions if item['status'] == 'held'],
        'permit_consumed': len(spent),
        'permit_total': len(permits),
        'dispositions': dispositions,
        'permits': ledger,
        'retests': [{'ordinal': ordinal, **retests[ordinal]}
                    for ordinal in sorted(retests)],
    }
