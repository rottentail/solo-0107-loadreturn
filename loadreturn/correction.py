"""跨换班零点校正会签的领域规则。

一条零载参考是一份完整可解码的载回谱；其零载档（载荷为 0 的首档）的
加载读数 ``rise`` 即加载零点，卸载读数 ``fall`` 即卸载零点。

待校周期与参考共用一条实测时间轴：参考清单按实测顺序登记，每条参考用
``gap`` 表示它落在“第 gap 个待校周期之前”的分界（``gap=0`` 在全部周期
之前，``gap=n`` 在全部周期之后）。同一分界内的多份参考按清单实测顺序
排列。合并时间轴后，每个周期取紧邻其前、紧邻其后的参考作为前后参考。

规则要点（与任务约定一一对应）：

* 前后参考必须都存在，且与待校谱同台架、同停稳间隔，才可能会签；
* 两份参考的加载零点差、卸载零点差分别不超过各自允许漂移（等于上限通过）；
* 会签周期用“它前一份参考”的对应零点做减法校正，加载、卸载两列独立；
* 校正后读数越出有符号 16 位原读数边界时，该周期暂缓，不钳位、不出件；
* 同字节参考按原件指纹去重，重复登记不产生新的参考时段。
"""
from dataclasses import dataclass, field
from hashlib import sha256
import json

from .limits import MAX_READING, MIN_READING

LOAD_COLUMN = 'rise'
UNLOAD_COLUMN = 'fall'

# 稳定的裁决原因码，凭据与 HTTP 响应共用。
MISSING_BEFORE = 'missing_before_reference'
MISSING_AFTER = 'missing_after_reference'
FIXTURE_MISMATCH = 'fixture_mismatch'
INTERVAL_MISMATCH = 'interval_mismatch'
LOAD_DRIFT = 'load_drift_exceeded'
UNLOAD_DRIFT = 'unload_drift_exceeded'
OVERFLOW_LOAD = 'correction_overflow_load'
OVERFLOW_UNLOAD = 'correction_overflow_unload'

SIGNED = 'signed'
SUSPENDED = 'suspended'


@dataclass(frozen=True, slots=True)
class RefZero:
    """一份零载参考参与资格判断的最小观测。"""

    ref_id: str
    fixture: str
    interval_ms: int
    zero_rise: int
    zero_fall: int
    ordinal: int = 0


@dataclass(frozen=True, slots=True)
class PlacedRef:
    """已在时间轴上定位的唯一参考。"""

    ref: RefZero
    gap: int
    order: int


@dataclass(frozen=True, slots=True)
class ColumnCheck:
    column: str
    before_zero: int
    after_zero: int
    drift: int
    limit: int

    @property
    def within(self):
        return self.drift <= self.limit

    def to_credential(self):
        return {'column': self.column, 'before_zero': self.before_zero,
                'after_zero': self.after_zero, 'drift': self.drift,
                'limit': self.limit, 'within': self.within}


@dataclass(frozen=True, slots=True)
class OverflowRow:
    ordinal: int
    load: int
    column: str
    original: int
    corrected: int

    def to_credential(self):
        return {'ordinal': self.ordinal, 'load': self.load, 'column': self.column,
                'original': self.original, 'corrected': self.corrected}


@dataclass(slots=True)
class CycleJudgment:
    ordinal: int
    index: int
    before: PlacedRef | None
    after: PlacedRef | None
    load_check: ColumnCheck | None
    unload_check: ColumnCheck | None
    same_fixture: bool
    same_interval: bool
    reasons: list[str] = field(default_factory=list)
    decision: str = SUSPENDED
    correction_rise_zero: int | None = None
    correction_fall_zero: int | None = None
    overflow: list[OverflowRow] = field(default_factory=list)
    corrected_cycle: object | None = None

    @property
    def signed(self):
        return self.decision == SIGNED

    def bracket_credential(self):
        def ref_view(placed):
            if placed is None:
                return None
            return {'ref_id': placed.ref.ref_id, 'gap': placed.gap,
                    'order': placed.order, 'fixture': placed.ref.fixture,
                    'interval_ms': placed.ref.interval_ms,
                    'reference_ordinal': placed.ref.ordinal,
                    'zero_rise': placed.ref.zero_rise,
                    'zero_fall': placed.ref.zero_fall}

        return {'ordinal': self.ordinal, 'index': self.index,
                'before': ref_view(self.before), 'after': ref_view(self.after),
                'same_fixture': self.same_fixture,
                'same_interval': self.same_interval,
                'load': self.load_check.to_credential() if self.load_check else None,
                'unload': self.unload_check.to_credential() if self.unload_check else None,
                'correction': ({'load_zero': self.correction_rise_zero,
                                'unload_zero': self.correction_fall_zero}
                               if self.correction_rise_zero is not None else None),
                'overflow': [row.to_credential() for row in self.overflow],
                'reasons': list(self.reasons), 'decision': self.decision}


def canonical_digest(value):
    """对凭据裁决核心做确定性 SHA-256，供重做判断时比对。"""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)
    return sha256(text.encode('utf-8')).hexdigest()


def merge_timeline(cycle_count, placed):
    """把参考按分界合并进周期序列，返回每个周期的 (前参考, 后参考)。

    合并顺序为：gap0 参考、周期0、gap1 参考、周期1、……、周期 n-1、gap n 参考。
    同一 gap 内保持 ``order``（清单实测顺序）。分界可以稀疏：某周期的前后
    参考是整条时间轴上紧邻它的参考，允许跨过没有参考的分界。
    """
    ordered = sorted(placed, key=lambda item: (item.gap, item.order))
    for item in ordered:
        if not 0 <= item.gap <= cycle_count:
            raise ValueError('参考分界超出待校周期范围')

    brackets = []
    for index in range(cycle_count):
        before_candidates = [item for item in ordered if item.gap <= index]
        after_candidates = [item for item in ordered if item.gap >= index + 1]
        before = max(before_candidates, key=lambda item: (item.gap, item.order)) \
            if before_candidates else None
        after = min(after_candidates, key=lambda item: (item.gap, item.order)) \
            if after_candidates else None
        brackets.append((before, after))
    return brackets


def qualify_cycle(cycle, index, before, after, fixture, interval_ms,
                  load_limit, unload_limit):
    """只做参考资格与漂移裁决，不做校正。"""
    verdict = CycleJudgment(ordinal=cycle.ordinal, index=index,
                            before=before, after=after,
                            load_check=None, unload_check=None,
                            same_fixture=False, same_interval=False)
    if before is None:
        verdict.reasons.append(MISSING_BEFORE)
    if after is None:
        verdict.reasons.append(MISSING_AFTER)
    if before is not None and after is not None:
        verdict.same_fixture = (before.ref.fixture == after.ref.fixture
                                == fixture)
        verdict.same_interval = (before.ref.interval_ms == after.ref.interval_ms
                                 == interval_ms)
        if not verdict.same_fixture:
            verdict.reasons.append(FIXTURE_MISMATCH)
        if not verdict.same_interval:
            verdict.reasons.append(INTERVAL_MISMATCH)
        verdict.load_check = ColumnCheck(
            LOAD_COLUMN, before.ref.zero_rise, after.ref.zero_rise,
            abs(before.ref.zero_rise - after.ref.zero_rise), load_limit)
        verdict.unload_check = ColumnCheck(
            UNLOAD_COLUMN, before.ref.zero_fall, after.ref.zero_fall,
            abs(before.ref.zero_fall - after.ref.zero_fall), unload_limit)
        if not verdict.load_check.within:
            verdict.reasons.append(LOAD_DRIFT)
        if not verdict.unload_check.within:
            verdict.reasons.append(UNLOAD_DRIFT)
    return verdict


def apply_correction(verdict, cycle):
    """对已通过资格判断的周期做两列独立零点校正与边界核对。"""
    zero_rise = verdict.before.ref.zero_rise
    zero_fall = verdict.before.ref.zero_fall
    verdict.correction_rise_zero = zero_rise
    verdict.correction_fall_zero = zero_fall
    corrected_points = []
    for point in cycle.points:
        rise = point.rise - zero_rise
        fall = point.fall - zero_fall
        if not MIN_READING <= rise <= MAX_READING:
            verdict.overflow.append(OverflowRow(
                cycle.ordinal, point.load, LOAD_COLUMN, point.rise, rise))
        if not MIN_READING <= fall <= MAX_READING:
            verdict.overflow.append(OverflowRow(
                cycle.ordinal, point.load, UNLOAD_COLUMN, point.fall, fall))
        corrected_points.append((point.load, rise, fall))
    if verdict.overflow:
        codes = {row.column for row in verdict.overflow}
        if LOAD_COLUMN in codes:
            verdict.reasons.append(OVERFLOW_LOAD)
        if UNLOAD_COLUMN in codes:
            verdict.reasons.append(OVERFLOW_UNLOAD)
        verdict.decision = SUSPENDED
        verdict.corrected_cycle = None
        return verdict
    from .model import Cycle, Point
    verdict.corrected_cycle = Cycle(
        cycle.ordinal, tuple(Point(load, rise, fall)
                             for load, rise, fall in corrected_points))
    verdict.decision = SIGNED
    return verdict


def judge(record, placed, load_limit, unload_limit, correct=True):
    """对整份待校谱逐周期裁决，返回 (verdicts, signed_cycles)。"""
    brackets = merge_timeline(len(record.cycles), placed)
    verdicts = []
    signed = []
    for index, cycle in enumerate(record.cycles):
        before, after = brackets[index]
        verdict = qualify_cycle(cycle, index, before, after,
                                record.fixture, record.interval_ms,
                                load_limit, unload_limit)
        if not verdict.reasons and correct:
            apply_correction(verdict, cycle)
        elif verdict.reasons:
            verdict.decision = SUSPENDED
        verdicts.append(verdict)
        if verdict.signed and verdict.corrected_cycle is not None:
            signed.append(verdict.corrected_cycle)
    return verdicts, tuple(signed)


def judgment_core(record, placed, load_limit, unload_limit, verdicts):
    """构造凭据的裁决核心（可独立重做资格判断的全部输入与结论）。"""
    return {
        'schema': 'loadreturn.countersign-judgment/v1',
        'fixture': record.fixture,
        'interval_ms': record.interval_ms,
        'cycle_ordinals': [cycle.ordinal for cycle in record.cycles],
        'limits': {'load_drift': load_limit, 'unload_drift': unload_limit},
        'references': [
            {'ref_id': item.ref.ref_id, 'gap': item.gap, 'order': item.order,
             'fixture': item.ref.fixture, 'interval_ms': item.ref.interval_ms,
             'reference_ordinal': item.ref.ordinal,
             'zero_rise': item.ref.zero_rise, 'zero_fall': item.ref.zero_fall}
            for item in sorted(placed, key=lambda item: item.order)],
        'cycles': [verdict.bracket_credential() for verdict in verdicts],
        'signed_ordinals': [v.ordinal for v in verdicts if v.signed],
        'suspended': [{'ordinal': v.ordinal, 'reasons': list(v.reasons)}
                     for v in verdicts if not v.signed],
    }


QUALIFICATION_REASONS = frozenset({
    MISSING_BEFORE, MISSING_AFTER, FIXTURE_MISMATCH, INTERVAL_MISMATCH,
    LOAD_DRIFT, UNLOAD_DRIFT})


def _qualification_view(ordinal, index, core, refs):
    """只用凭据中的参考观测重做单周期的参考资格判断。"""
    brackets = merge_timeline(len(core['cycle_ordinals']), refs)
    before, after = brackets[index]

    class _Cycle:
        pass
    cycle = _Cycle()
    cycle.ordinal = ordinal
    verdict = qualify_cycle(cycle, index, before, after, core['fixture'],
                            core['interval_ms'], core['limits']['load_drift'],
                            core['limits']['unload_drift'])
    return verdict


def recompute_core(core):
    """仅凭凭据核心重做“参考资格判断”，返回 (差异列表, 重算逐周期视图)。

    校正溢出依赖待校谱档位，不属于参考资格判断；凭据摘要仍覆盖完整裁决，
    配合留证原件可在工位侧重做整单（见 countersign.verify_credential）。
    """
    refs = [PlacedRef(RefZero(item['ref_id'], item['fixture'],
                              item['interval_ms'], item['zero_rise'],
                              item['zero_fall'], item.get('reference_ordinal', 0)),
                      item['gap'], item['order'])
            for item in core['references']]
    ordinals = core['cycle_ordinals']
    mismatches = []
    recomputed_cycles = []
    for index, ordinal in enumerate(ordinals):
        verdict = _qualification_view(ordinal, index, core, refs)
        view = verdict.bracket_credential()
        recomputed_cycles.append(view)
        stored = core['cycles'][index]
        for key in ('ordinal', 'same_fixture', 'same_interval', 'load', 'unload'):
            if view.get(key) != stored.get(key):
                mismatches.append({'ordinal': ordinal, 'field': key,
                                   'stored': stored.get(key),
                                   'recomputed': view.get(key)})
        fresh_qual_reasons = list(verdict.reasons)
        stored_qual_reasons = [reason for reason in stored.get('reasons', [])
                               if reason in QUALIFICATION_REASONS]
        if fresh_qual_reasons != stored_qual_reasons:
            mismatches.append({'ordinal': ordinal, 'field': 'qualification_reasons',
                               'stored': stored_qual_reasons,
                               'recomputed': fresh_qual_reasons})
        qual_passes = not fresh_qual_reasons
        stored_signed = stored.get('decision') == SIGNED
        if qual_passes != stored_signed and not (
                stored_signed is False and stored.get('reasons')
                and all(r not in QUALIFICATION_REASONS for r in stored['reasons'])):
            # 存储为暂缓且原因全部是校正溢出时，资格本身仍通过，不算差异。
            mismatches.append({'ordinal': ordinal, 'field': 'decision',
                               'stored': stored.get('decision'),
                               'recomputed': SIGNED if qual_passes else SUSPENDED})
    qual_ordinals = [view['ordinal'] for view in recomputed_cycles
                     if not [r for r in view['reasons'] if r in QUALIFICATION_REASONS]]
    stored_qual_ordinals = [cycle['ordinal'] for cycle in core['cycles']
                            if not [r for r in cycle.get('reasons', [])
                                    if r in QUALIFICATION_REASONS]]
    if qual_ordinals != stored_qual_ordinals:
        mismatches.append({'field': 'qualification_ordinals',
                           'stored': stored_qual_ordinals, 'recomputed': qual_ordinals})
    return mismatches, recomputed_cycles


def recompute_full(record, core):
    """用取回的待校谱规范记录与凭据中的参考定位，重做整单裁决。"""
    refs = [PlacedRef(RefZero(item['ref_id'], item['fixture'],
                              item['interval_ms'], item['zero_rise'],
                              item['zero_fall'], item.get('reference_ordinal', 0)),
                      item['gap'], item['order'])
            for item in core['references']]
    verdicts, signed = judge(record, refs, core['limits']['load_drift'],
                             core['limits']['unload_drift'], correct=True)
    expected = judgment_core(record, refs, core['limits']['load_drift'],
                             core['limits']['unload_drift'], verdicts)
    mismatches = []
    if expected['signed_ordinals'] != core['signed_ordinals']:
        mismatches.append({'field': 'signed_ordinals',
                           'stored': core['signed_ordinals'],
                           'recomputed': expected['signed_ordinals']})
    if expected['suspended'] != core['suspended']:
        mismatches.append({'field': 'suspended', 'stored': core['suspended'],
                           'recomputed': expected['suspended']})
    for fresh, stored in zip(expected['cycles'], core['cycles']):
        for key in ('decision', 'reasons'):
            if fresh.get(key) != stored.get(key):
                mismatches.append({'ordinal': stored['ordinal'], 'field': key,
                                   'stored': stored.get(key),
                                   'recomputed': fresh.get(key)})
    return mismatches, tuple(cycle.ordinal for cycle in signed)
