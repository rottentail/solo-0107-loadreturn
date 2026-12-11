"""r007 零点校正会签的标准库测试（不依赖第三方测试框架）。

运行：python3 -m unittest discover -s tests -v
端到端剧本另由 ``python3 -m loadreturn.r007`` 执行（57 项核对）。
"""
import base64
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loadreturn import codec, forms  # noqa: E402
from loadreturn.correction import (PlacedRef, RefZero, judge, merge_timeline,  # noqa: E402
                                   LOAD_DRIFT, SIGNED, SUSPENDED)
from loadreturn.vault import Vault  # noqa: E402
from loadreturn import countersign  # noqa: E402
from loadreturn.r007 import run_scenario  # noqa: E402
from loadreturn.model import Cycle, Point, Record  # noqa: E402


def ref(ref_id, zr, zf, gap, order, fixture='ARBOR7', interval=200):
    return PlacedRef(RefZero(ref_id, fixture, interval, zr, zf), gap, order)


def record_with(rows_by_ordinal):
    cycles = [Cycle(ordinal, tuple(Point(*row) for row in rows))
              for ordinal, rows in rows_by_ordinal]
    return Record('ARBOR7', 200, tuple(cycles))


class TimelineTests(unittest.TestCase):
    def test_zipper_brackets_three_cycles_with_four_refs(self):
        placed = [ref('r0', 0, 0, 0, 0), ref('r1', 1, 1, 1, 1),
                  ref('r2', 8, 2, 2, 2), ref('r3', 9, 4, 3, 3)]
        brackets = merge_timeline(3, placed)
        self.assertEqual([(b.ref.ref_id, a.ref.ref_id) for b, a in brackets],
                         [('r0', 'r1'), ('r1', 'r2'), ('r2', 'r3')])

    def test_sparse_boundaries_use_nearest_ref_across_gaps(self):
        # 128 周期、4 个分界：gap 0/43/86/128。
        placed = [ref('B0', 0, 0, 0, 0), ref('B1', 2, 1, 43, 1),
                  ref('B2', 3, 3, 86, 2), ref('B3', 5, 4, 128, 3)]
        brackets = merge_timeline(128, placed)
        self.assertEqual(brackets[0][0].ref.ref_id, 'B0')
        self.assertEqual(brackets[0][1].ref.ref_id, 'B1')
        self.assertEqual(brackets[42][0].ref.ref_id, 'B0')
        self.assertEqual(brackets[42][1].ref.ref_id, 'B1')
        self.assertEqual(brackets[43][0].ref.ref_id, 'B1')
        self.assertEqual(brackets[43][1].ref.ref_id, 'B2')
        self.assertEqual(brackets[85][0].ref.ref_id, 'B1')
        self.assertEqual(brackets[85][1].ref.ref_id, 'B2')
        self.assertEqual(brackets[86][0].ref.ref_id, 'B2')
        self.assertEqual(brackets[86][1].ref.ref_id, 'B3')
        self.assertEqual(brackets[127][0].ref.ref_id, 'B2')
        self.assertEqual(brackets[127][1].ref.ref_id, 'B3')

    def test_late_ref_inserts_before_original_after_ref_within_gap(self):
        # 32 是第 2 个周期（index 1）；迟到参考与原后参考同在 gap 2，
        # 清单实测顺序 RN 在前、R2 在后。
        placed = [ref('R0', 0, 0, 0, 0), ref('R1', 1, 1, 1, 1),
                  ref('RN', 2, 2, 2, 2), ref('R2', 8, 2, 2, 3),
                  ref('R3', 9, 4, 3, 4)]
        brackets = merge_timeline(3, placed)
        self.assertEqual((brackets[1][0].ref.ref_id, brackets[1][1].ref.ref_id),
                         ('R1', 'RN'))
        # 33 的前参考仍是同 gap 中更晚的 R2。
        self.assertEqual((brackets[2][0].ref.ref_id, brackets[2][1].ref.ref_id),
                         ('R2', 'R3'))


class QualificationTests(unittest.TestCase):
    def test_drift_boundary_equality_passes_and_load_failure_suspends(self):
        record = record_with([(32, [[0, -8, -6], [10, 0, 0]])])
        placed = [ref('R1', 1, 1, 0, 0), ref('R2', 8, 2, 1, 1)]
        verdicts, signed = judge(record, placed, 3, 3)
        v = verdicts[0]
        self.assertIn(LOAD_DRIFT, v.reasons)
        self.assertEqual(v.decision, SUSPENDED)
        self.assertEqual(signed, ())
        # 上限放到 7 时等于漂移，通过并按前参考 (1,1) 校正。
        verdicts2, signed2 = judge(record, placed, 7, 7)
        self.assertEqual(verdicts2[0].decision, SIGNED)
        self.assertEqual(signed2[0].points[0].rise, -8 - 1)
        self.assertEqual(signed2[0].points[0].fall, -6 - 1)

    def test_columns_independent(self):
        record = record_with([(1, [[0, 0, 0], [10, 1, 1]])])
        # 加载漂移超限、卸载合格。
        placed = [ref('a', 0, 0, 0, 0), ref('b', 5, 1, 1, 1)]
        verdicts, _ = judge(record, placed, 3, 3)
        self.assertEqual(verdicts[0].reasons, ['load_drift_exceeded'])
        self.assertFalse(verdicts[0].load_check.within)
        self.assertTrue(verdicts[0].unload_check.within)

    def test_missing_and_mismatch(self):
        record = record_with([(1, [[0, 0, 0], [10, 1, 1]])])
        verdicts, _ = judge(record, [], 3, 3)
        self.assertEqual(set(verdicts[0].reasons),
                         {'missing_before_reference', 'missing_after_reference'})
        placed = [ref('a', 0, 0, 0, 0, fixture='OTHER'),
                  ref('b', 0, 0, 1, 1, interval=400)]
        verdicts, _ = judge(record, placed, 3, 3)
        self.assertIn('fixture_mismatch', verdicts[0].reasons)
        self.assertIn('interval_mismatch', verdicts[0].reasons)

    def test_overflow_both_boundaries_suspends(self):
        upper = record_with([(1, [[0, 32767, 0], [5, 1, 1]])])
        placed = [ref('a', -5, 0, 0, 0), ref('b', -4, 0, 1, 1)]
        verdicts, signed = judge(upper, placed, 3, 3)
        v = verdicts[0]
        self.assertEqual(v.decision, SUSPENDED)
        self.assertIn('correction_overflow_load', v.reasons)
        self.assertEqual(signed, ())

        lower = record_with([(2, [[0, 0, -32768], [5, 1, 1]])])
        placed = [ref('a', 0, 1, 0, 0), ref('b', 0, 2, 1, 1)]
        verdicts, signed = judge(lower, placed, 3, 3)
        v = verdicts[0]
        self.assertIn('correction_overflow_unload', v.reasons)
        self.assertTrue(any(row.corrected == -32769 for row in v.overflow))

        edge = record_with([(3, [[0, 32767, -32768], [5, 1, 1]])])
        placed = [ref('a', 0, 0, 0, 0), ref('b', 0, 0, 1, 1)]
        verdicts, signed = judge(edge, placed, 3, 3)
        self.assertEqual(verdicts[0].decision, SIGNED)
        self.assertEqual(signed[0].points[0].rise, 32767)
        self.assertEqual(signed[0].points[0].fall, -32768)


class OperationIntegrationTests(unittest.TestCase):
    def _mint(self, doc, version=1):
        return base64.b64encode(codec.encode(forms.source(doc), version)).decode()

    def test_round1_only_31_33_and_credential_reverifies(self):
        main = {'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': [
            {'ordinal': 31, 'rows': [[0, -9, -7], [30, 21, 25]]},
            {'ordinal': 32, 'rows': [[0, -8, -6], [30, 22, 27]]},
            {'ordinal': 33, 'rows': [[0, -9, -7], [30, 21, 25]]}]}
        content = self._mint(main)

        def r(zr, zf, o):
            return self._mint({'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles':
                               [{'ordinal': o, 'rows': [[0, zr, zf], [10, zr + 1, zf + 1]]}]})

        with tempfile.TemporaryDirectory() as home:
            vault = Vault(home)
            result = countersign.countersign(vault, {
                'content': content,
                'references': [r(0, 0, 1), r(1, 1, 2), r(8, 2, 3), r(9, 4, 4)],
                'load_drift_limit': 3, 'unload_drift_limit': 3, 'version': 1})
            self.assertEqual(result['signed_ordinals'], [31, 33])
            self.assertEqual(result['suspended'][0]['ordinal'], 32)
            self.assertIn('load_drift_exceeded', result['suspended'][0]['reasons'])
            checked = countersign.verify_credential(vault, {'credential': result['credential']})
            self.assertTrue(checked['ok'])
            self.assertTrue(checked['full_recompute_ok'])
            # 台账文件落盘且可取回。
            sheet, credential = vault.ledger.load_sheet(result['sheet_id'])
            self.assertEqual(sheet['sheet_id'], result['sheet_id'])
            self.assertEqual(credential['decision_digest'], result['credential']['decision_digest'])


class ScenarioAcceptanceTests(unittest.TestCase):
    def test_full_r007_narrative_57_checks(self):
        report = run_scenario()
        self.assertTrue(report['passed'],
                        msg='\n'.join(c['name'] for c in report['checks'] if not c['ok']))
        self.assertGreaterEqual(report['check_total'], 57)


if __name__ == '__main__':
    unittest.main(verbosity=2)
