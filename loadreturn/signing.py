"""会签单的本机持久台账。

每张会签单是 ``signings/sheets/<sheet_id>/`` 下的不可变目录：

* ``credential.json`` —— 可独立重做参考资格判断的凭据；
* ``sheet.json``      —— 本次会签的请求摘要、逐周期裁决与成品身份。

第二张会签单只新增目录，绝不改写第一张单的文件；因此旧成品与旧凭据始终
指向原决策。索引 ``index.json`` 用进程锁与文件锁保护并发会签。
"""
import fcntl
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .fault import Rejection

SIGNINGS_DIR = 'signings'
SHEETS_DIR = 'sheets'
CREDENTIAL_FILE = 'credential.json'
SHEET_FILE = 'sheet.json'
INDEX_FILE = 'index.json'
LOCK_FILE = 'index.lock'


def utc_now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_sheet_id():
    return 'CS-' + uuid.uuid4().hex[:16]


def write_json_atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.write-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as target:
            json.dump(value, target, ensure_ascii=False, indent=2,
                      sort_keys=False, allow_nan=False)
            target.write('\n')
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class SigningLedger:
    def __init__(self, home):
        self.root = Path(home) / SIGNINGS_DIR
        self.sheets_root = self.root / SHEETS_DIR
        self.sheets_root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / INDEX_FILE
        self.lock_path = self.root / LOCK_FILE
        self._thread_lock = threading.Lock()
        if not self.index_path.exists():
            write_json_atomic(self.index_path, {'sheets': []})

    def _lock_index(self):
        self._thread_lock.acquire()
        self._lock_handle = open(self.lock_path, 'a+')
        fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_EX)

    def _unlock_index(self):
        try:
            fcntl.flock(self._lock_handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._lock_handle.close()
            del self._lock_handle
            self._thread_lock.release()

    def _read_index(self):
        try:
            with self.index_path.open('r', encoding='utf-8') as source:
                value = json.load(source)
            if not isinstance(value, dict) or not isinstance(value.get('sheets'), list):
                raise ValueError('index shape')
            return value
        except (OSError, ValueError, json.JSONDecodeError) as error:
            raise Rejection('ledger', '会签台账索引暂不可读', status=500) from error

    def _write_index(self, value):
        write_json_atomic(self.index_path, value)

    def create_sheet(self, credential, sheet_record):
        sheet_id = sheet_record['sheet_id']
        core = credential['judgment_core']
        directory = self.sheets_root / sheet_id
        if directory.exists():
            raise Rejection('sheet_exists', '会签单编号重复', status=409)
        directory.mkdir(parents=True, exist_ok=False)
        write_json_atomic(directory / CREDENTIAL_FILE, credential)
        write_json_atomic(directory / SHEET_FILE, sheet_record)
        artifact = sheet_record.get('artifact')
        entry = {
            'sheet_id': sheet_id,
            'issued_at': sheet_record['issued_at'],
            'fixture': credential['fixture'],
            'interval_ms': credential['interval_ms'],
            'content_id': credential['content_id'],
            'artifact_id': artifact.get('original_id') if artifact else None,
            'signed_ordinals': core['signed_ordinals'],
            'suspended': core['suspended'],
            'reference_count': len(core['references']),
        }
        self._lock_index()
        try:
            index = self._read_index()
            if any(item.get('sheet_id') == sheet_id for item in index['sheets']):
                raise Rejection('sheet_exists', '会签单编号重复', status=409)
            index['sheets'].append(entry)
            self._write_index(index)
        finally:
            self._unlock_index()
        return entry

    def list_sheets(self):
        return self._read_index()['sheets']

    def sheet_path(self, sheet_id):
        if not isinstance(sheet_id, str) or not sheet_id.startswith('CS-') \
                or len(sheet_id) != 19 or any(ch not in '0123456789abcdef-'
                                                for ch in sheet_id[3:]):
            raise Rejection('sheet_id', '会签单编号应为 CS- 加 16 位小写十六进制',
                            status=400)
        return self.sheets_root / sheet_id

    def load_sheet(self, sheet_id):
        directory = self.sheet_path(sheet_id)
        try:
            with (directory / SHEET_FILE).open('r', encoding='utf-8') as source:
                sheet = json.load(source)
            with (directory / CREDENTIAL_FILE).open('r', encoding='utf-8') as source:
                credential = json.load(source)
        except FileNotFoundError as error:
            raise Rejection('sheet_missing', '没有这张会签单', status=404) from error
        except (OSError, json.JSONDecodeError) as error:
            raise Rejection('ledger', '会签单文件已损坏', status=409) from error
        return sheet, credential

    def credential_bytes_digest(self, sheet_id):
        path = self.sheet_path(sheet_id) / CREDENTIAL_FILE
        from hashlib import sha256
        return sha256(path.read_bytes()).hexdigest()
