"""r006 交班接收流程的标准库 unittest 入口。

直接复用 ``loadreturn.handover_drill`` 中按任务叙述编排的 69 项核验
（含真实本机 HTTP 往返）。运行：

    python3 -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loadreturn.handover_drill import run_all  # noqa: E402


class HandoverNarrativeTests(unittest.TestCase):
    def test_r006_handover_narrative(self):
        report = run_all(use_http=True)
        failed = [item for item in report['checks'] if not item['ok']]
        self.assertEqual(report['passed'], report['total'],
                         msg='全部核验应通过；失败项：\n'
                         + '\n'.join(f"- {item['name']} — {item['detail']}" for item in failed))


if __name__ == '__main__':
    unittest.main(verbosity=2)
