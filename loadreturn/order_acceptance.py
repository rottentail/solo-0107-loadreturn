"""周期更改单工作流的端到端验收（标准库，隔离临时目录）。

覆盖任务要求的全部硬性条款：

* 用 ``arbor-r2.lrq``（日间谱）与 ``arbor-repeat.lrq`` 出 31 号更改单；
* 同一张单分别应用到读数相同、字节不同的 ``arbor-r1.lrq`` / ``arbor-r2.lrq``，
  成品 31 号完整采用复测网格，其余周期逐档保持基谱；
* 基谱仅在 33 号改一笔 → 整单拒绝并说明差异周期；
* 单内同一周期两份替换 → 整单拒绝；封签被改 → 整单拒绝；
* 样例生成器 128×256 谱只重测最后一个周期：出单→应用→复读 < 3 s，
  更改单 ≤ 16 KiB；
* 同一张单分别请求匹配基谱与异义基谱，只有匹配请求交付成品；
* 命令行 ``python3 -m loadreturn.order`` 可独立出单与应用。

运行：``python3 -m loadreturn.order_acceptance``
"""
from __future__ import annotations

import base64
import copy
import json
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import codec, forms
from .assets import ROOT
from .example_records import workload
from .model import Cycle, Point
from .order import ORDER_LIMIT, apply_order, parse_order
from .server import PREFIX, Workstation

EXAMPLES = ROOT / 'examples'
LIMIT_SECONDS = 3.0


class Report:
    def __init__(self):
        self.checks = []

    def check(self, name, ok, **detail):
        entry = {'name': name, 'ok': bool(ok)}
        entry.update(detail)
        self.checks.append(entry)
        if not ok:
            print(f'FAIL {name}: {detail}', file=sys.stderr)
        return bool(ok)

    @property
    def ok(self):
        return all(item['ok'] for item in self.checks)


def example_b64(name):
    return base64.b64encode((EXAMPLES / name).read_bytes()).decode('ascii')


def api(port, action, payload):
    request = Request(
        f'http://127.0.0.1:{port}{PREFIX}api/{action}',
        json.dumps(payload).encode('utf-8'),
        {'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode('utf-8'))
    except HTTPError as error:
        return error.code, json.loads(error.read().decode('utf-8'))


def rows_of(cycle):
    return [[point.load, point.rise, point.fall] for point in cycle.points]


def run():
    report = Report()
    started = time.perf_counter()

    r1_raw = (EXAMPLES / 'arbor-r1.lrq').read_bytes()
    r2_raw = (EXAMPLES / 'arbor-r2.lrq').read_bytes()
    repeat_raw = (EXAMPLES / 'arbor-repeat.lrq').read_bytes()
    r1 = codec.decode(r1_raw)
    r2 = codec.decode(r2_raw)
    repeat = codec.decode(repeat_raw)
    repeat31 = repeat.record.cycles[0]
    expected_base_trace = r1.trace_id
    report.check('sample-identities-r1-r2-same-trace', r1.trace_id == r2.trace_id,
                trace_id=r1.trace_id)

    with tempfile.TemporaryDirectory(prefix='lr-order-') as home, \
            tempfile.TemporaryDirectory(prefix='lr-order-cli-') as cli_home:
        server = Workstation(0, home)
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        port = server.server_port
        cli_dir = Path(cli_home)
        try:
            # ---------- 1. 用两份样例谱出 31 号单（HTTP） ----------
            status, issued = api(port, 'issue_order', {
                'base': example_b64('arbor-r2.lrq'),
                'remeasure': example_b64('arbor-repeat.lrq'),
                'ordinal': 31})
            report.check('issue-sample-http-200', status == 200, http=status,
                         error=issued.get('error'))
            order_doc = issued.get('order')
            order_bytes = base64.b64decode(issued.get('order_b64', '')) if status == 200 else b''
            report.check('issue-sample-order-size', len(order_bytes) <= ORDER_LIMIT,
                          order_bytes=len(order_bytes), limit=ORDER_LIMIT)
            report.check('issue-sample-pins-base-trace',
                         issued.get('base_trace_id') == expected_base_trace,
                         base_trace_id=issued.get('base_trace_id'))
            report.check('issue-sample-only-31',
                         [item['ordinal'] for item in issued.get('replacements', [])] == [31])
            if order_doc:
                report.check('issue-sample-grid-is-repeat-grid',
                             order_doc['replacements'][0]['rows'] == rows_of(repeat31))
                parse_order(order_bytes)  # 出单产物必须能被接收方解析

            # ---------- 2. 同一张单分别应用到 r1 / r2 ----------
            applied_traces = {}
            for name, raw in (('arbor-r1.lrq', r1_raw), ('arbor-r2.lrq', r2_raw)):
                status, result = api(port, 'apply_order',
                                      {'order': order_doc, 'base': base64.b64encode(raw).decode()})
                ok = status == 200 and 'content' in result
                detail = {'http': status, 'error': result.get('error')}
                report.check(f'apply-{name}-delivers', ok, **detail)
                if ok:
                    finished = codec.decode(base64.b64decode(result['content']))
                    applied_traces[name] = finished.trace_id
                    c31 = finished.record.cycles[0]
                    report.check(f'apply-{name}-cycle31-adopts-repeat-grid', c31 == repeat31)
                    base_verified = r1 if name.endswith('r1.lrq') else r2
                    untouched = all(
                        finished_cycle == base_cycle
                        for finished_cycle, base_cycle in zip(
                            (c for c in finished.record.cycles if c.ordinal != 31),
                            (c for c in base_verified.record.cycles if c.ordinal != 31)))
                    report.check(f'apply-{name}-other-cycles-tierwise-keep', untouched)
                    report.check(f'apply-{name}-readback-identity',
                                 result['trace_id'] == finished.trace_id)
            report.check('apply-r1-r2-finished-same-reading-fingerprint',
                         applied_traces.get('arbor-r1.lrq') == applied_traces.get('arbor-r2.lrq')
                         == repeat.trace_id,
                         traces=applied_traces, repeat_trace=repeat.trace_id)

            # ---------- 3. 同一请求序列：匹配基谱交付，33 号改一笔的异义基谱拒绝 ----------
            status, match = api(port, 'apply_order',
                                {'order': order_doc, 'base': example_b64('arbor-r1.lrq')})
            report.check('two-requests-matching-delivers',
                         status == 200 and bool(match.get('content')), http=status)

            c33 = r1.record.cycles[2]
            zero_point = c33.points[0]
            mutated_c33 = replace(c33, points=(replace(zero_point, fall=zero_point.fall - 1),)
                                  + c33.points[1:])
            divergent_record = replace(
                r1.record,
                cycles=tuple(mutated_c33 if cycle.ordinal == 33 else cycle
                             for cycle in r1.record.cycles))
            divergent_raw = codec.encode(divergent_record, 1)
            status, rejected = api(port, 'apply_order',
                                   {'order': order_doc,
                                    'base': base64.b64encode(divergent_raw).decode()})
            error = rejected.get('error') or {}
            report.check('two-requests-divergent-rejected-whole',
                         status == 422 and error.get('code') == 'base_identity'
                         and '33' in error.get('message', '') and 'content' not in rejected,
                         http=status, error=error)

            # ---------- 4. 单内同一周期两份替换 → 整单拒绝 ----------
            duplicate_doc = copy.deepcopy(order_doc)
            extra = copy.deepcopy(order_doc['replacements'][0])
            extra['rows'][0] = [0, 0, 0]
            duplicate_doc['replacements'].append(extra)
            status, rejected = api(port, 'apply_order',
                                   {'order': duplicate_doc, 'base': example_b64('arbor-r1.lrq')})
            error = rejected.get('error') or {}
            report.check('duplicate-replacement-rejected',
                         status == 422 and error.get('code') == 'order_duplicate'
                         and '两份' in error.get('message', '') and 'content' not in rejected,
                         http=status, error=error)
            dup_path = cli_dir / 'duplicate.lrco'
            dup_path.write_text(json.dumps(duplicate_doc, separators=(',', ':')),
                                encoding='utf-8')
            dup_out = cli_dir / 'duplicate-finished.lrq'
            proc = subprocess.run(
                [sys.executable, '-m', 'loadreturn.order', 'apply',
                 '--order', str(dup_path), '--base', str(EXAMPLES / 'arbor-r1.lrq'),
                 '--output', str(dup_out)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=20)
            report.check('duplicate-cli-rejected-no-output',
                         proc.returncode == 2 and not dup_out.exists()
                         and '"order_duplicate"' in proc.stderr,
                         returncode=proc.returncode, stderr=proc.stderr.strip()[-240:])

            # ---------- 5. 封签篡改 → 整单拒绝 ----------
            tampered = copy.deepcopy(order_doc)
            tampered['replacements'][0]['rows'][1][1] += 1
            status, rejected = api(port, 'apply_order',
                                   {'order': tampered, 'base': example_b64('arbor-r1.lrq')})
            error = rejected.get('error') or {}
            report.check('seal-tamper-rejected',
                         status == 422 and error.get('code') == 'order_seal',
                         http=status, error=error)

            # ---------- 6. HTTP 别名入口可用 ----------
            status, alias = api(port, 'order_issue', {
                'base': example_b64('arbor-r1.lrq'),
                'remeasure': example_b64('arbor-repeat.lrq'), 'ordinal': 31})
            report.check('alias-order_issue-works', status == 200
                         and alias.get('base_trace_id') == expected_base_trace, http=status)
            status, alias_apply = api(port, 'change_order', {
                'action': 'apply', 'order': order_doc, 'base': example_b64('arbor-r2.lrq')})
            report.check('alias-change_order-apply-works',
                         status == 200 and bool(alias_apply.get('content')), http=status)

            # ---------- 7. 128×256 大谱：只重测最后一个周期，计时与体积 ----------
            source = workload(128, 256)
            base_record = forms.source(source)
            big_base_raw = codec.encode(base_record, 2)
            jump_last = workload(128, 256, jump=True)['cycles'][-1]
            last_ordinal = jump_last['ordinal']
            new_last = Cycle(last_ordinal, tuple(Point(*row) for row in jump_last['rows']))
            remeasure_record = replace(
                base_record,
                cycles=tuple(new_last if cycle.ordinal == last_ordinal else cycle
                             for cycle in base_record.cycles))
            big_repeat_raw = codec.encode(remeasure_record, 2)

            clock_start = time.perf_counter()
            status, big_issued = api(port, 'issue_order', {
                'base': base64.b64encode(big_base_raw).decode(),
                'remeasure': base64.b64encode(big_repeat_raw).decode(),
                'ordinal': last_ordinal})
            issue_ms = (time.perf_counter() - clock_start) * 1000
            report.check('big-issue-200', status == 200, http=status,
                         error=big_issued.get('error'), issue_ms=round(issue_ms, 1))
            big_order_bytes = base64.b64decode(big_issued.get('order_b64', ''))
            report.check('big-order-within-16KiB', len(big_order_bytes) <= ORDER_LIMIT,
                         order_bytes=len(big_order_bytes), limit=ORDER_LIMIT)

            clock_apply = time.perf_counter()
            status, big_applied = api(port, 'apply_order', {
                'order': big_issued.get('order'),
                'base': base64.b64encode(big_base_raw).decode()})
            apply_http_ms = (time.perf_counter() - clock_apply) * 1000
            report.check('big-apply-200', status == 200, http=status,
                         error=big_applied.get('error'), apply_http_ms=round(apply_http_ms, 1))
            if status == 200:
                finished = codec.decode(base64.b64decode(big_applied['content']))  # 复读
                total_seconds = time.perf_counter() - clock_start
                report.check('big-total-under-3s', total_seconds < LIMIT_SECONDS,
                             total_seconds=round(total_seconds, 4), limit_seconds=LIMIT_SECONDS)
                report.check('big-finished-cycle-count', len(finished.record.cycles) == 128,
                             cycles=len(finished.record.cycles))
                last_cycle = finished.record.cycles[-1]
                report.check('big-last-cycle-fully-remeasured',
                             last_cycle.ordinal == last_ordinal
                             and last_cycle.points == new_last.points
                             and len(last_cycle.points) == 256)
                others_kept = all(
                    got == original
                    for got, original in zip(finished.record.cycles[:-1],
                                             base_record.cycles[:-1]))
                report.check('big-other-127-cycles-tierwise-kept', others_kept)

                # 同一张大单：异义基谱（33 号改一笔）与样例基谱都必须被拒。
                c33_big = base_record.cycles[2]
                p0_big = c33_big.points[0]
                mutated_big = replace(
                    base_record,
                    cycles=tuple(
                        replace(c33_big, points=(replace(p0_big, rise=p0_big.rise + 1),)
                                + c33_big.points[1:])
                        if cycle.ordinal == 33 else cycle
                        for cycle in base_record.cycles))
                status, rejected_big = api(port, 'apply_order', {
                    'order': big_issued['order'],
                    'base': base64.b64encode(codec.encode(mutated_big, 2)).decode()})
                error = rejected_big.get('error') or {}
                report.check('big-same-order-divergent-base-rejected',
                             status == 422 and error.get('code') == 'base_identity'
                             and '33' in error.get('message', '')
                             and 'content' not in rejected_big,
                             http=status, error=error)
                status, rejected_sample = api(port, 'apply_order', {
                    'order': big_issued['order'], 'base': example_b64('arbor-r2.lrq')})
                error = rejected_sample.get('error') or {}
                report.check('big-order-on-sample-base-rejected',
                             status == 422 and error.get('code') == 'base_identity',
                             http=status, error=error)

            # ---------- 8. 命令行独立出单 / 应用（含大谱计时） ----------
            cli_order = cli_dir / 'sample.lrco'
            proc = subprocess.run(
                [sys.executable, '-m', 'loadreturn.order', 'issue',
                 '--base', str(EXAMPLES / 'arbor-r2.lrq'),
                 '--remeasure', str(EXAMPLES / 'arbor-repeat.lrq'),
                 '--ordinal', '31', '--output', str(cli_order)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=20)
            report.check('cli-issue-sample', proc.returncode == 0 and cli_order.exists()
                         and cli_order.stat().st_size <= ORDER_LIMIT,
                         returncode=proc.returncode, stderr=proc.stderr.strip()[-240:],
                         order_bytes=cli_order.stat().st_size if cli_order.exists() else 0)
            cli_finished = cli_dir / 'r1-via-cli.lrq'
            proc = subprocess.run(
                [sys.executable, '-m', 'loadreturn.change', 'apply',
                 '--order', str(cli_order), '--base', str(EXAMPLES / 'arbor-r1.lrq'),
                 '--output', str(cli_finished)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=20)
            cli_ok = proc.returncode == 0 and cli_finished.exists()
            if cli_ok:
                cli_verified = codec.decode(cli_finished.read_bytes())
                cli_ok = cli_verified.record.cycles[0] == repeat31
            report.check('cli-apply-via-change-module', cli_ok,
                         returncode=proc.returncode, stderr=proc.stderr.strip()[-240:])

            big_base_path = cli_dir / 'big-base.lrq'
            big_rep_path = cli_dir / 'big-repeat.lrq'
            big_order_path = cli_dir / 'big.lrco'
            big_out_path = cli_dir / 'big-finished.lrq'
            big_base_path.write_bytes(big_base_raw)
            big_rep_path.write_bytes(big_repeat_raw)
            cli_clock = time.perf_counter()
            p_issue = subprocess.run(
                [sys.executable, '-m', 'loadreturn.change_order', 'issue',
                 '--base', str(big_base_path), '--remeasure', str(big_rep_path),
                 '--ordinal', str(last_ordinal), '--output', str(big_order_path)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=30)
            p_apply = subprocess.run(
                [sys.executable, '-m', 'loadreturn.order', 'apply',
                 '--order', str(big_order_path), '--base', str(big_base_path),
                 '--output', str(big_out_path)],
                cwd=str(ROOT), capture_output=True, text=True, timeout=30)
            cli_total = time.perf_counter() - cli_clock
            cli_big_ok = (p_issue.returncode == 0 and p_apply.returncode == 0
                          and big_out_path.exists() and big_order_path.stat().st_size <= ORDER_LIMIT)
            if cli_big_ok:
                verified = codec.decode(big_out_path.read_bytes())
                cli_big_ok = (len(verified.record.cycles) == 128
                              and verified.record.cycles[-1].points == new_last.points)
            report.check('cli-big-flow-under-3s', cli_big_ok and cli_total < LIMIT_SECONDS,
                         cli_total_seconds=round(cli_total, 4),
                         order_bytes=big_order_path.stat().st_size if big_order_path.exists() else 0,
                         issue_rc=p_issue.returncode, apply_rc=p_apply.returncode,
                         stderr=(p_issue.stderr or p_apply.stderr).strip()[-240:])

            # ---------- 9. 随库交付的样例单据文件 ----------
            shipped = EXAMPLES / 'arbor-cycle31-order.lrco'
            if shipped.exists():
                shipped_order = parse_order(shipped.read_bytes())
                shipped_ok = (shipped_order.base_trace_id == expected_base_trace
                              and shipped_order.replacements[0].ordinal == 31)
                applied_shipped = apply_order(shipped.read_bytes(), r1_raw)
                shipped_ok = shipped_ok and applied_shipped.verified.record.cycles[0] == repeat31
                report.check('shipped-example-order-applies', shipped_ok,
                             path=str(shipped), bytes=shipped.stat().st_size)
            else:
                report.check('shipped-example-order-applies', False,
                             path=str(shipped), reason='尚未生成随库单据')
        except Exception as exc:  # 验收脚本把意外异常也记为失败项，输出完整报告
            import traceback
            report.check('scenario-exception', False,
                         error=f'{type(exc).__name__}: {exc}',
                         traceback=traceback.format_exc()[-1200:])
        finally:
            server.shutdown()
            runner.join(timeout=5)

    total_ms = round((time.perf_counter() - started) * 1000, 1)
    document = {'ok': report.ok, 'total_ms': total_ms,
                'check_count': len(report.checks),
                'passed': sum(1 for item in report.checks if item['ok']),
                'checks': report.checks}
    print(json.dumps(document, ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


def main():
    raise SystemExit(run())


if __name__ == '__main__':
    main()
