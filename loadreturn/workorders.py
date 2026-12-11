"""复测工单的留档与交接。

工单以两侧原件指纹和复核参数派生身份，一经登记不再改写。交接时重新读取
两侧原字节并核对指纹，因此旧工单在补测产生新原件之后仍能原样复现。
"""
import json
import os
import re
import tempfile
from pathlib import Path
from .codec import decode
from .fault import Rejection
from .retest import identify

KEY = re.compile(r'[0-9a-f]{64}\Z', re.ASCII)


class WorkOrders:
    def __init__(self, home):
        self.directory = Path(home) / 'retests'
        self.sources = Path(home) / 'retest-sources'
        self.directory.mkdir(parents=True, exist_ok=True)
        self.sources.mkdir(parents=True, exist_ok=True)

    def _key(self, value, label):
        if not isinstance(value, str) or not KEY.fullmatch(value):
            raise Rejection('identity', f'{label}应为 64 位小写十六进制', status=400)
        return value

    def _publish(self, target, data):
        fd, temporary = tempfile.mkstemp(prefix='.staging-', dir=target.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, target)
                fresh = True
            except FileExistsError:
                fresh = False
        finally:
            os.unlink(temporary)
        directory = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return fresh

    def _keep(self, verified):
        """把工单依赖的原字节按指纹留档，同指纹只写一次。"""
        path = self.sources / (self._key(verified.raw_id, '原件指纹') + '.lrq')
        if not path.exists():
            self._publish(path, verified.raw)
        with path.open('rb') as stream:
            raw = stream.read()
        try:
            stored = decode(raw)
        except Rejection as error:
            raise Rejection('invalid_original', '工单原件已损坏，暂不可交接', status=409) from error
        if stored.raw_id != verified.raw_id:
            raise Rejection('digest_mismatch', '工单原件指纹不符')
        return stored

    def _load(self, key, label):
        path = self.sources / (self._key(key, '原件指纹') + '.lrq')
        try:
            with path.open('rb') as stream:
                raw = stream.read()
        except FileNotFoundError as error:
            raise Rejection('missing_original', f'工单{label}原件不在档案中', status=404) from error
        try:
            stored = decode(raw)
        except Rejection as error:
            raise Rejection('invalid_original', f'工单{label}原件已损坏，暂不可交接',
                            status=409) from error
        if stored.raw_id != key:
            raise Rejection('digest_mismatch', f'工单{label}原件指纹不符')
        return stored

    def register(self, work_order_id, identity, plan, left, right):
        self._keep(left)
        self._keep(right)
        path = self.directory / (self._key(work_order_id, '工单号') + '.json')
        if path.exists():
            return self.read(work_order_id)['plan'], False
        record = {'schema': 1, 'work_order_id': work_order_id, 'identity': identity,
                  'plan': plan, 'left_id': left.raw_id, 'right_id': right.raw_id}
        self._publish(path, json.dumps(record, ensure_ascii=False, sort_keys=True,
                                       separators=(',', ':')).encode('utf-8'))
        return plan, True

    def read(self, work_order_id):
        path = self.directory / (self._key(work_order_id, '工单号') + '.json')
        try:
            with path.open('rb') as stream:
                raw = stream.read()
        except FileNotFoundError as error:
            raise Rejection('missing_work_order', '复测档案中没有该工单', status=404) from error
        try:
            record = json.loads(raw.decode('utf-8'))
        except (ValueError, UnicodeDecodeError) as error:
            raise Rejection('invalid_work_order', '工单档案已损坏，暂不可交接', status=409) from error
        if record.get('work_order_id') != work_order_id:
            raise Rejection('invalid_work_order', '工单档案与工单号不符', status=409)
        if not isinstance(record.get('identity'), dict) \
                or identify(record['identity']) != work_order_id:
            raise Rejection('invalid_work_order', '工单档案身份与工单号不符', status=409)
        return {'work_order_id': record['work_order_id'], 'identity': record['identity'],
                'plan': record['plan'],
                'left': self._load(record['left_id'], '左侧'),
                'right': self._load(record['right_id'], '右侧')}
