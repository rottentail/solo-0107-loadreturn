"""零点校正会签工位操作：接收待校谱与参考清单，出校正谱件和凭据。"""
import json
import re

from . import codec, correction, forms, receipts
from .fault import Rejection
from .model import Record
from .rules import integer
from .signing import new_sheet_id, utc_now_iso
from .correction import canonical_digest

HEX64 = re.compile(r'[0-9a-f]{64}\Z', re.ASCII)


def _limits(data):
    """解析两列独立漂移上限，支持规范字段与少量别名。"""
    load = data.get('load_drift_limit', data.get('load_limit'))
    unload = data.get('unload_drift_limit', data.get('unload_limit'))
    nested = data.get('drift')
    if isinstance(nested, dict):
        load = nested.get('load_drift', nested.get('load', load))
        unload = nested.get('unload_drift', nested.get('unload', unload))
    scalar = data.get('drift_limit')
    if scalar is not None:
        if load is None:
            load = scalar
        if unload is None:
            unload = scalar
    if load is None or unload is None:
        raise Rejection('limits', '须提供加载、卸载两列允许漂移上限'
                                  '（load_drift_limit、unload_drift_limit）', status=400)
    integer(load, 0, 65535, '加载漂移上限')
    integer(unload, 0, 65535, '卸载漂移上限')
    return load, unload


def _parse_reference(item, record, entry_index, vault):
    """把一条清单登记解析为 (Verified, 放置字段)。

    参考可以内联 Base64 原件，也可以引用已送入留证的原件指纹
    （``{"original_id": "<sha256>"}``，或直接给 64 位小写十六进制串），
    以承接“参考晚于待校原件才送进留证”的现场顺序。
    """
    if isinstance(item, str):
        if HEX64.fullmatch(item):
            verified = vault.recall(item)
            placement = None
            placement_kind = 'vault_id'
        else:
            content_text = item
            placement = None
            placement_kind = 'list_order'
            try:
                verified = codec.decode(forms.blob(content_text))
            except Rejection as error:
                raise Rejection('reference_invalid',
                                f'第 {entry_index + 1} 条参考不是完整合法谱件：{error}',
                                status=422) from error
    elif isinstance(item, dict):
        placement = {key: item[key] for key in
                     ('position', 'after_ordinal', 'before_ordinal') if key in item}
        placement_kind = next(iter(placement), None)
        if 'content' in item:
            content_text = item['content']
            try:
                verified = codec.decode(forms.blob(content_text))
            except Rejection as error:
                raise Rejection('reference_invalid',
                                f'第 {entry_index + 1} 条参考不是完整合法谱件：{error}',
                                status=422) from error
        elif 'original_id' in item:
            try:
                verified = vault.recall(item['original_id'])
            except Rejection as error:
                raise Rejection('reference_missing',
                                f'第 {entry_index + 1} 条参考在留证中不可取回：{error}',
                                status=409) from error
            if placement_kind is None:
                placement_kind = 'vault_id'
        else:
            raise Rejection('reference_shape',
                            f'第 {entry_index + 1} 条参考须含 content 或 original_id',
                            status=400)
    else:
        raise Rejection('reference_shape', f'第 {entry_index + 1} 条参考须为 Base64 文本、'
                                          '指纹串或对象', status=400)
    return verified, placement, placement_kind


def _resolve_gap(placement, kind, record, n_cycles):
    if kind is None:
        return None
    if kind == 'position':
        value = placement['position']
        integer(value, 0, n_cycles, '参考分界位置')
        return value
    ordinals = [cycle.ordinal for cycle in record.cycles]
    if kind == 'after_ordinal':
        ordinal = placement['after_ordinal']
        integer(ordinal, 1, 2**32 - 1, '参考后挂周期号')
        if ordinal not in ordinals:
            raise Rejection('placement_cycle',
                            f'参考挂接的周期 {ordinal} 不在待校谱中', status=400)
        return ordinals.index(ordinal) + 1
    if kind == 'before_ordinal':
        ordinal = placement['before_ordinal']
        integer(ordinal, 1, 2**32 - 1, '参考前挂周期号')
        if ordinal not in ordinals:
            raise Rejection('placement_cycle',
                            f'参考挂接的周期 {ordinal} 不在待校谱中', status=400)
        return ordinals.index(ordinal)
    raise Rejection('placement', '参考分界只支持 position、after_ordinal、before_ordinal',
                    status=400)


def _reference_zero(verified):
    zero_point = verified.record.cycles[0].points[0]
    return correction.RefZero(
        ref_id=verified.raw_id, fixture=verified.record.fixture,
        interval_ms=verified.record.interval_ms,
        zero_rise=zero_point.rise, zero_fall=zero_point.fall,
        ordinal=verified.record.cycles[0].ordinal)


def parse_manifest(data, record, vault):
    """解析并去重参考清单，返回 (placed, entries_view, duplicates)。"""
    if not isinstance(data, dict):
        raise Rejection('request', '请求须为 JSON 对象', status=400)
    raw_references = data.get('references')
    if not isinstance(raw_references, list) or not raw_references:
        raise Rejection('references', '须提供按实测顺序登记的非空参考清单', status=400)
    n_cycles = len(record.cycles)

    parsed = []
    for index, item in enumerate(raw_references):
        verified, placement, kind = _parse_reference(item, record, index, vault)
        gap = _resolve_gap(placement, kind, record, n_cycles) if placement else None
        parsed.append({'index': index, 'verified': verified, 'gap': gap,
                       'kind': kind, 'raw_placement': placement})

    # 同字节参考按原件指纹去重；保留第一次登记的时间位置。
    kept_by_id = {}
    unique = []
    duplicates = []
    for entry in parsed:
        ref_id = entry['verified'].raw_id
        if ref_id in kept_by_id:
            duplicates.append({
                'entry_index': entry['index'], 'ref_id': ref_id,
                'kept_entry_index': kept_by_id[ref_id],
                'same_bytes': True})
            continue
        kept_by_id[ref_id] = entry['index']
        unique.append(entry)

    explicit = [entry['gap'] is not None for entry in unique]
    if any(explicit) and not all(explicit):
        raise Rejection('placement',
                         '参考清单中所有参考须统一使用分界位置，或全部按清单顺序自动拉链',
                         status=400)
    if not any(explicit):
        if len(unique) != n_cycles + 1:
            raise Rejection('placement',
                            f'无分界位置时参考数须为周期数加一（{n_cycles + 1}）'
                            '才能逐周期前后夹合；否则请用 position/after_ordinal 定位',
                            status=400)
        for order, entry in enumerate(unique):
            entry['gap'] = order

    placed = []
    references_view = []
    for order, entry in enumerate(unique):
        ref_zero = _reference_zero(entry['verified'])
        placed.append(correction.PlacedRef(ref_zero, entry['gap'], order))
        references_view.append({
            'order': order, 'entry_index': entry['index'], 'ref_id': ref_zero.ref_id,
            'trace_id': entry['verified'].trace_id, 'bytes': len(entry['verified'].raw),
            'fixture': ref_zero.fixture, 'interval_ms': ref_zero.interval_ms,
            'reference_ordinal': ref_zero.ordinal,
            'position_gap': entry['gap'], 'placement': entry['kind'] or 'zipper',
            'zero_rise': ref_zero.zero_rise, 'zero_fall': ref_zero.zero_fall})
    return placed, references_view, duplicates, parsed


def countersign(vault, data):
    # 会签请求字段比既有操作丰富（参考清单与分界），使用专用宽松解析。
    content_text = data.get('content') if isinstance(data, dict) else None
    if not isinstance(content_text, str):
        raise Rejection('content', '待校谱字段须为 Base64 文本', status=400)
    version = data.get('version', 2)
    integer(version, 1, 2, '输出谱代')
    load_limit, unload_limit = _limits(data)

    source_verified = codec.decode(forms.blob(content_text))
    record = source_verified.record

    placed, references_view, duplicates, parsed = parse_manifest(data, record, vault)

    # 原件留证：待校谱与每份唯一参考都按指纹登记，重复字节幂等复用。
    source_stamped = vault.stamp(source_verified)
    stamp_fresh = {source_verified.raw_id: source_stamped}
    for entry in parsed:
        if entry['verified'].raw_id not in stamp_fresh:
            stamp_fresh[entry['verified'].raw_id] = vault.stamp(entry['verified'])
    for view in references_view:
        view['stamp_fresh'] = stamp_fresh[view['ref_id']]

    verdicts, signed_cycles = correction.judge(
        record, placed, load_limit, unload_limit, correct=True)
    core = correction.judgment_core(record, placed, load_limit, unload_limit, verdicts)
    digest = correction.canonical_digest(core)

    sheet_id = new_sheet_id()
    issued_at = utc_now_iso()

    artifact_view = None
    artifact_identity = None
    if signed_cycles:
        corrected = Record(record.fixture, record.interval_ms, signed_cycles)
        output = codec.decode(codec.encode(corrected, version))
        vault.stamp(output)
        artifact_view = receipts.artifact(output)
        artifact_identity = receipts.identity(output)

    credential = {
        'credential_kind': 'loadreturn.countersign-credential/v1',
        'sheet_id': sheet_id,
        'issued_at': issued_at,
        'fixture': record.fixture,
        'interval_ms': record.interval_ms,
        'content_id': source_verified.raw_id,
        'content_trace_id': source_verified.trace_id,
        'content_bytes': len(source_verified.raw),
        'limits': {'load_drift': load_limit, 'unload_drift': unload_limit},
        'submitted_entries': len(parsed),
        'unique_references': len(placed),
        'duplicates': duplicates,
        'judgment_core': core,
        'decision_digest': digest,
    }

    sheet_record = {
        'sheet_id': sheet_id,
        'issued_at': issued_at,
        'credential_digest': digest,
        'request': {
            'content_id': source_verified.raw_id,
            'version': version,
            'load_drift_limit': load_limit,
            'unload_drift_limit': unload_limit,
            'submitted_reference_entries': len(parsed),
            'unique_references': len(placed),
        },
        'references': references_view,
        'duplicates': duplicates,
        'cycles': [verdict.bracket_credential() for verdict in verdicts],
        'signed_ordinals': core['signed_ordinals'],
        'suspended': core['suspended'],
        'artifact': artifact_identity,
    }
    entry = vault.ledger.create_sheet(credential, sheet_record)

    response = {
        'sheet_id': sheet_id,
        'issued_at': issued_at,
        'fixture': record.fixture,
        'interval_ms': record.interval_ms,
        'content_id': source_verified.raw_id,
        'trace_id': source_verified.trace_id,
        'limits': credential['limits'],
        'submitted_entries': len(parsed),
        'unique_references': len(placed),
        'duplicates': duplicates,
        'references': references_view,
        'cycles': sheet_record['cycles'],
        'signed_ordinals': core['signed_ordinals'],
        'suspended': core['suspended'],
        'accepted': not core['suspended'],
        'credential': credential,
        'sheet_index_entry': entry,
        'artifact': artifact_view,
    }
    if artifact_view is not None:
        # 方便浏览器与复读工具直接按既有下载约定取件。
        response['content'] = artifact_view['content']
        response['original_id'] = artifact_view['original_id']
        response['trace_id'] = artifact_view['trace_id']
        response['version'] = artifact_view['version']
        response['bytes'] = artifact_view['bytes']
    return response


def verify_credential(vault, data):
    if not isinstance(data, dict):
        raise Rejection('request', '请求须为 JSON 对象', status=400)
    if 'sheet_id' in data:
        sheet_id = data['sheet_id']
        _, credential = vault.ledger.load_sheet(sheet_id)
    elif 'credential' in data:
        credential = data['credential']
        if isinstance(credential, str):
            try:
                credential = json.loads(credential)
            except json.JSONDecodeError as error:
                raise Rejection('credential', '凭据不是可读 JSON', status=400) from error
        if not isinstance(credential, dict):
            raise Rejection('credential', '凭据须为 JSON 对象', status=400)
    else:
        raise Rejection('credential', '须提供 credential 或 sheet_id', status=400)

    core = credential.get('judgment_core')
    stored_digest = credential.get('decision_digest')
    if not isinstance(core, dict) or not isinstance(stored_digest, str):
        raise Rejection('credential', '凭据缺少裁决核心或摘要', status=400)

    mismatches, _ = correction.recompute_core(core)
    digest_ok = correction.canonical_digest(core) == stored_digest

    reference_checks = []
    vault_ok = True
    for ref in core.get('references', []):
        check = {'ref_id': ref['ref_id'], 'vault_present': False, 'zeros_match': False}
        try:
            original = vault.recall(ref['ref_id'])
        except Rejection as error:
            check['error'] = error.code
            vault_ok = False
        else:
            zero = original.record.cycles[0].points[0]
            check['vault_present'] = True
            check['zeros_match'] = (
                zero.rise == ref['zero_rise'] and zero.fall == ref['zero_fall']
                and original.record.fixture == ref['fixture']
                and original.record.interval_ms == ref['interval_ms'])
            check['original_id_ok'] = original.raw_id == ref['ref_id']
            if not check['zeros_match'] or not check.get('original_id_ok', True):
                vault_ok = False
        reference_checks.append(check)

    # 留证齐全时，取回待校谱原件并按凭据中的参考定位重做整单（含校正溢出）。
    full_ok = None
    full_mismatches = []
    content_id = credential.get('content_id')
    if content_id and vault_ok:
        try:
            source_original = vault.recall(content_id)
        except Rejection:
            full_ok = False
            full_mismatches.append({'field': 'content_id', 'error': '待校谱原件不可取回'})
        else:
            full_mismatches, _ = correction.recompute_full(source_original.record, core)
            full_ok = not full_mismatches
            if full_mismatches:
                mismatches.extend(full_mismatches)

    ok = digest_ok and not mismatches
    return {
        'ok': ok,
        'digest_ok': digest_ok,
        'vault_ok': vault_ok,
        'full_recompute_ok': full_ok,
        'mismatches': mismatches,
        'reference_checks': reference_checks,
        'signed_ordinals': core.get('signed_ordinals'),
        'suspended': core.get('suspended'),
        'sheet_id': credential.get('sheet_id'),
    }


def list_sheets(vault, data):
    forms.fields(data)
    return {'sheets': vault.ledger.list_sheets()}


def get_sheet(vault, data):
    sheet_id, = forms.fields(data, 'sheet_id')
    sheet, credential = vault.ledger.load_sheet(sheet_id)
    return {'sheet': sheet, 'credential': credential}
