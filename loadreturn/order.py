"""周期更改单（Cycle Change Order）。

一张更改单是一个可下载、可转交、可在另一工位独立应用的 JSON 单据（扩展名
``.lrco``）。单据固定指向某个基谱的**读数指纹**（``trace_id``，原样代含尾签
编码的 SHA-256），并携带一个或多个周期的完整替换网格。接收方应用时：

1. 严格解析单据并核对封签，逐条校验替换记录的领域约束；
2. 完整解码来件基谱，核对其读数指纹与单据所指一致（r1/r2 字节不同但读数
   指纹相同，因此同一张单可分别应用）；
3. 任一条件失败都整单拒收，不写出任何成品；
4. 全部通过后逐周期拼接，编码并复读，才交付 ``.lrq`` 成品。

单据为紧凑 UTF-8 JSON，128 周期 × 256 档中只替换一个 256 档周期时仍远低于
16 KiB 上限。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import blocks, codec, cycles, plain
from .fault import Rejection
from .model import Cycle, Point, Record, Verified
from .request import unique_object
from .rules import integer, metadata, points, record as validate_record

ORDER_KIND = 'lrq-cycle-order'
ORDER_FORMAT = 1
ORDER_EXT = '.lrco'
ORDER_LIMIT = 16 * 1024
SEAL_HEX = 64
DIGEST_HEX = 16
_TRACE_RE = re.compile(r'[0-9a-f]{64}\Z')
_DIGEST_RE = re.compile(r'[0-9a-f]{16}\Z')

_DOC_KEYS = {'kind', 'format', 'fixture', 'interval_ms', 'base_trace_id',
             'base_cycle_digests', 'replacements', 'seal'}
_ITEM_KEYS = {'ordinal', 'rows'}


def canonical_json(value) -> bytes:
    """封签与身份摘要使用的确定性 JSON 编码。"""
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'),
                      sort_keys=True).encode('utf-8')


def cycle_digest(cycle: Cycle) -> str:
    """单个周期原样代块的短摘要，用于在身份不符时定位差异周期。"""
    block = blocks.write((cycle,), plain)
    return hashlib.sha256(block).hexdigest()[:DIGEST_HEX]


@dataclass(frozen=True, slots=True)
class Order:
    """已通过解析与封签核对的更改单。"""

    fixture: str
    interval_ms: int
    base_trace_id: str
    base_digests: dict[int, str]
    replacements: tuple[Cycle, ...]
    seal: str

    @property
    def order_id(self) -> str:
        return self.seal

    def summary(self) -> dict:
        return {
            'kind': ORDER_KIND,
            'format': ORDER_FORMAT,
            'order_id': self.seal,
            'fixture': self.fixture,
            'interval_ms': self.interval_ms,
            'base_trace_id': self.base_trace_id,
            'replacements': [
                {'ordinal': cycle.ordinal, 'points': len(cycle.points)}
                for cycle in self.replacements
            ],
        }


def issue_order(base: Verified, remeasure: Verified, ordinal) -> tuple[Order, bytes]:
    """用基谱与复测谱出单：只取复测谱中指定周期的完整网格作为替换记录。"""
    integer(ordinal, 1, 2**32 - 1, '更换周期号')
    target = cycles.one(remeasure.record, ordinal)
    replacement = Cycle(target.ordinal, target.points)
    # 出单前先按领域规则复核替换网格（解码时已查过，这里再冻结一次）。
    points(replacement.points)

    base_digests = {cycle.ordinal: cycle_digest(cycle) for cycle in base.record.cycles}
    protected = {
        'kind': ORDER_KIND,
        'format': ORDER_FORMAT,
        'fixture': base.record.fixture,
        'interval_ms': base.record.interval_ms,
        'base_trace_id': base.trace_id,
        'base_cycle_digests': {str(number): digest for number, digest in base_digests.items()},
        'replacements': [
            {'ordinal': replacement.ordinal,
             'rows': [[point.load, point.rise, point.fall] for point in replacement.points]}
        ],
    }
    seal = hashlib.sha256(canonical_json(protected)).hexdigest()
    document = dict(protected)
    document['seal'] = seal
    raw = canonical_json(document)
    if len(raw) > ORDER_LIMIT:
        raise Rejection('order_limit',
                         f'更改单为 {len(raw)} 字节，超过 {ORDER_LIMIT} 字节（16 KiB）上限',
                         status=413)
    order = parse_order(raw)  # 出单即按接收方规则复读一遍
    return order, raw


def issue_order_bytes(base_raw: bytes, remeasure_raw: bytes, ordinal) -> bytes:
    """字节级出单：输入两份 .lrq 原件字节，返回 .lrco 单据文件字节。"""
    _, raw = issue_order(codec.decode(base_raw), codec.decode(remeasure_raw), ordinal)
    return raw


def _decode_json(data: bytes):
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=unique_object)
    except UnicodeDecodeError as error:
        raise Rejection('order_json', '更改单不是 UTF-8 文本', 0) from error
    except ValueError as error:
        raise Rejection('order_json', f'更改单 JSON 无法读取：{error}', 0) from error


def validate_document(doc) -> Order:
    if not isinstance(doc, dict):
        raise Rejection('order_shape', '更改单须为 JSON 对象', status=400)
    if set(doc) != _DOC_KEYS:
        missing = sorted(_DOC_KEYS - set(doc))
        unknown = sorted(set(doc) - _DOC_KEYS)
        detail = []
        if missing:
            detail.append('缺少字段 ' + '、'.join(missing))
        if unknown:
            detail.append('含未知字段 ' + '、'.join(unknown))
        raise Rejection('order_shape', '更改单结构不合规（' + '；'.join(detail) + '）', status=400)

    if doc['kind'] != ORDER_KIND:
        raise Rejection('order_kind', '不是载回谱周期更改单（kind 不符）', status=400)
    if type(doc['format']) is not int or doc['format'] != ORDER_FORMAT:
        raise Rejection('order_format', '不支持的更改单格式版本', status=400)

    metadata(doc['fixture'], doc['interval_ms'])

    base_trace = doc['base_trace_id']
    if not isinstance(base_trace, str) or not _TRACE_RE.fullmatch(base_trace):
        raise Rejection('order_identity', '单据所指基谱读数指纹须为 64 位小写十六进制', status=400)

    seal = doc['seal']
    if not isinstance(seal, str) or not _TRACE_RE.fullmatch(seal) or len(seal) != SEAL_HEX:
        raise Rejection('order_seal', '更改单封签须为 64 位十六进制摘要', status=400)

    digest_doc = doc['base_cycle_digests']
    if not isinstance(digest_doc, dict) or not digest_doc:
        raise Rejection('order_shape', '更改单须列明基谱各周期摘要', status=400)
    base_digests: dict[int, str] = {}
    for key, digest in digest_doc.items():
        if not isinstance(key, str) or not key.isdecimal():
            raise Rejection('order_shape', '基谱周期摘要的键须为周期号十进制文本', status=400)
        number = int(key)
        integer(number, 1, 2**32 - 1, '基谱周期号')
        if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
            raise Rejection('order_shape', f'周期 {number} 的摘要须为 16 位十六进制', status=400)
        if number in base_digests:
            raise Rejection('order_duplicate', f'基谱周期 {number} 的摘要重复，整单拒绝')
        base_digests[number] = digest

    replacements_doc = doc['replacements']
    if not isinstance(replacements_doc, list) or not replacements_doc:
        raise Rejection('order_shape', '更改单须至少包含一条周期替换记录', status=400)

    replacements: list[Cycle] = []
    seen: set[int] = set()
    for index, item in enumerate(replacements_doc):
        if not isinstance(item, dict) or set(item) != _ITEM_KEYS:
            raise Rejection('order_shape',
                            f'第 {index + 1} 条替换记录须只含 ordinal 与 rows', status=400)
        ordinal = item['ordinal']
        integer(ordinal, 1, 2**32 - 1, '替换周期号')
        rows_doc = item['rows']
        if not isinstance(rows_doc, list):
            raise Rejection('order_shape', f'周期 {ordinal} 的替换档位须为数组', status=400)
        integer(len(rows_doc), 2, 256, f'周期 {ordinal} 档位数')
        points_list: list[Point] = []
        for row_index, row in enumerate(rows_doc):
            if not isinstance(row, list) or len(row) != 3:
                raise Rejection('order_shape',
                                f'周期 {ordinal} 第 {row_index + 1} 档须为 [载荷, 加载读数, 卸载读数]')
            load, rise, fall = row
            points_list.append(Point(load, rise, fall))
        cycle = Cycle(ordinal, tuple(points_list))
        try:
            points(cycle.points)
        except Rejection as error:
            raise Rejection(error.code,
                            f'更改单周期 {ordinal} 的替换记录不合规：{error}',
                            error.offset) from error
        if ordinal in seen:
            raise Rejection('order_duplicate',
                            f'更改单对周期 {ordinal} 给了两份替换记录，按整单拒绝处理')
        seen.add(ordinal)
        replacements.append(cycle)

    # 封签覆盖除 seal 外的全部受保护字段；重复替换等结构问题已先行裁决。
    protected = {key: value for key, value in doc.items() if key != 'seal'}
    expected = hashlib.sha256(canonical_json(protected)).hexdigest()
    if not hmac.compare_digest(expected, seal):
        raise Rejection('order_seal',
                        '更改单封签校验失败：单据所指基谱身份或替换记录可能被改动，整单拒绝')

    return Order(doc['fixture'], doc['interval_ms'], base_trace,
                 base_digests, tuple(replacements), seal)


def parse_order(raw) -> Order:
    """解析并校验更改单文件字节（或 JSON 文本）。"""
    if isinstance(raw, str):
        data = raw.encode('utf-8')
    elif isinstance(raw, (bytes, bytearray, memoryview)):
        data = bytes(raw)
    else:
        raise Rejection('order_shape', '更改单须为 JSON 文本或字节', status=400)
    if len(data) > ORDER_LIMIT:
        raise Rejection('order_limit',
                        f'更改单为 {len(data)} 字节，超过 {ORDER_LIMIT} 字节（16 KiB）上限',
                        status=413)
    doc = _decode_json(data)
    return validate_document(doc)


def coerce_order(value) -> Order:
    """接受 Order、已解析单据 dict、JSON 文本或 Base64 单据字节。"""
    if isinstance(value, Order):
        return value
    if isinstance(value, dict):
        return validate_document(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return parse_order(bytes(value))
    if isinstance(value, str):
        try:
            return parse_order(value)
        except Rejection as first:
            try:
                return parse_order(base64.b64decode(value, validate=True))
            except (ValueError, Rejection):
                raise first
    raise Rejection('order_shape', '更改单字段类型无法识别', status=400)


@dataclass(frozen=True, slots=True)
class Applied:
    verified: Verified
    order: Order
    replaced: tuple[int, ...]
    base_trace_id: str


def apply_order(order_value, base_raw: bytes, version: int | None = None) -> Applied:
    """把更改单独立应用到基谱原件字节；成功才返回复读后的成品。"""
    order = coerce_order(order_value)
    base = codec.decode(base_raw)  # 基谱先经完整外封与记录核验
    if base.trace_id != order.base_trace_id:
        differences: list[tuple[int, str]] = []
        for ordinal, digest in sorted(order.base_digests.items()):
            actual = next((cycle for cycle in base.record.cycles
                           if cycle.ordinal == ordinal), None)
            if actual is None:
                differences.append((ordinal, f'周期 {ordinal} 在来件基谱中缺失'))
            elif cycle_digest(actual) != digest:
                differences.append((ordinal, f'周期 {ordinal} 读数与单据所指基谱不同'))
        extra = sorted(cycle.ordinal for cycle in base.record.cycles
                       if cycle.ordinal not in order.base_digests)
        message = (
            '基谱读数身份核对未通过：更改单指向读数指纹 '
            f'{order.base_trace_id[:16]}…，来件基谱读数指纹为 {base.trace_id[:16]}…；'
            '单据与来件不是同一基谱，整单拒绝，未生成成品'
        )
        if differences:
            shown = [text for _, text in differences[:8]]
            if len(differences) > 8:
                shown.append(f'等共 {len(differences)} 个周期')
            message += '；差异定位：' + '、'.join(shown)
        if extra:
            tail = '、'.join(str(number) for number in extra[:8])
            if len(extra) > 8:
                tail += f' 等 {len(extra)} 个'
            message += f'；来件另有单据未列的周期 {tail}'
        raise Rejection('base_identity', message)

    if (base.record.fixture, base.record.interval_ms) != (order.fixture, order.interval_ms):
        raise Rejection('base_metadata',
                        '基谱的台架代号或停稳间隔与更改单记载不一致，整单拒绝')

    replacement_map = {cycle.ordinal: cycle for cycle in order.replacements}
    for ordinal in replacement_map:
        if not any(cycle.ordinal == ordinal for cycle in base.record.cycles):
            raise Rejection('order_target_missing',
                            f'基谱中没有周期 {ordinal}，更改单只能替换已存在的周期，整单拒绝')

    new_cycles = tuple(replacement_map.get(cycle.ordinal, cycle)
                       for cycle in base.record.cycles)
    new_record = Record(base.record.fixture, base.record.interval_ms, new_cycles)
    validate_record(new_record)

    output_version = base.version if version is None else integer(version, 1, 2, '成品谱代')
    encoded = codec.encode(new_record, output_version)
    finished = codec.decode(encoded)  # 成品必须经编码后复读
    return Applied(finished, order, tuple(replacement_map), base.trace_id)


def apply_order_bytes(order_value, base_raw: bytes, version: int | None = None) -> bytes:
    """字节级应用：输入 .lrco 单据（字节/文本/dict）与基谱 .lrq 字节，返回成品 .lrq 字节。

    身份不符或单据违规时抛出 :class:`Rejection`，不会返回任何成品字节。
    """
    return apply_order(order_value, base_raw, version).verified.raw


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.lrco-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _print_json(value, stream=sys.stdout) -> None:
    print(json.dumps(value, ensure_ascii=False, separators=(',', ':')), file=stream)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='python3 -m loadreturn.order',
        description='载回谱周期更改单：出单、核对并独立应用')
    sub = parser.add_subparsers(dest='command', required=True)

    issue = sub.add_parser('issue', help='用基谱与复测谱出一张周期更改单')
    issue.add_argument('--base', required=True, type=Path, help='日间基谱 .lrq（如 arbor-r2.lrq）')
    issue.add_argument('--remeasure', required=True, type=Path, help='复测谱 .lrq（如 arbor-repeat.lrq）')
    issue.add_argument('--ordinal', required=True, type=int, help='只替换的周期号（如 31）')
    issue.add_argument('--output', required=True, type=Path, help='写出的更改单路径（建议 .lrco）')

    apply = sub.add_parser('apply', help='把更改单应用到接收方基谱并写出成品 .lrq')
    apply.add_argument('--order', required=True, type=Path, help='更改单 .lrco 文件')
    apply.add_argument('--base', required=True, type=Path, help='接收方基谱 .lrq（r1 或 r2 均可）')
    apply.add_argument('--output', required=True, type=Path, help='写出的可复读成品 .lrq 路径')
    apply.add_argument('--version', type=int, choices=(1, 2), default=None,
                       help='成品谱代；默认沿用基谱谱代')

    show = sub.add_parser('show', help='查看更改单内容与大小')
    show.add_argument('--order', required=True, type=Path)
    return parser


def main(argv=None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == 'issue':
            base = codec.decode(args.base.read_bytes())
            remeasure = codec.decode(args.remeasure.read_bytes())
            order, raw = issue_order(base, remeasure, args.ordinal)
            atomic_write(args.output, raw)
            _print_json({'ok': True, 'command': 'issue',
                         'order_path': str(args.output), 'order_bytes': len(raw),
                         **order.summary()})
            return 0

        if args.command == 'apply':
            order_raw = args.order.read_bytes()
            base_raw = args.base.read_bytes()
            started = time.perf_counter()
            applied = apply_order(order_raw, base_raw, args.version)
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            atomic_write(args.output, applied.verified.raw)
            verified = applied.verified
            _print_json({
                'ok': True, 'command': 'apply',
                'output': str(args.output), 'bytes': len(verified.raw),
                'original_id': verified.raw_id, 'trace_id': verified.trace_id,
                'version': verified.version,
                'base_trace_id': applied.base_trace_id,
                'order_id': applied.order.seal,
                'replaced': list(applied.replaced),
                'cycles': [{'ordinal': cycle.ordinal, 'points': len(cycle.points)}
                           for cycle in verified.record.cycles],
                'elapsed_ms': elapsed_ms,
            })
            return 0

        if args.command == 'show':
            raw = args.order.read_bytes()
            order = parse_order(raw)
            document = json.loads(raw.decode('utf-8'))
            print(json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True))
            print(f'# {args.order}: {len(raw)} 字节（上限 {ORDER_LIMIT}）；封签 {order.seal}',
                  file=sys.stderr)
            return 0
    except Rejection as error:
        detail = {'code': error.code, 'message': str(error)}
        if error.offset is not None:
            detail['offset'] = error.offset
        _print_json({'ok': False, 'error': detail}, sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
