"""Durable handover receipts for files landed by the measurement bench.

Every delivered ``.lrq`` file produces one receipt keyed by a deterministic
delivery id. Receipts are written atomically, so a crash can never leave a
half-written receipt that the sender could mistake for a finished handover.
"""
import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path
from .fault import Rejection

STABLE_EXTENSION = '.lrq'


def delivery_id(source_name, raw):
    """Identity of one delivery: same name and same bytes reuse the id."""
    digest = sha256()
    digest.update(source_name.encode('utf-8'))
    digest.update(b'\0')
    digest.update(raw)
    return digest.hexdigest()


class Journal:
    def __init__(self, home):
        self.home = Path(home)
        self.directory = self.home / 'journal'
        self.inbox = self.home / 'inbox'
        self.directory.mkdir(parents=True, exist_ok=True)

    def record(self, receipt):
        path = self.directory / (receipt['delivery_id'] + '.json')
        fd, temporary = tempfile.mkstemp(prefix='.receipt-', dir=self.directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as target:
                json.dump(receipt, target, ensure_ascii=False, separators=(',', ':'))
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, path)
            directory = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _read(self, path):
        try:
            with path.open(encoding='utf-8') as source:
                receipt = json.load(source)
        except (OSError, ValueError):
            return None
        if not isinstance(receipt, dict) or not isinstance(receipt.get('delivery_id'), str):
            return None
        return receipt

    def receipts(self):
        results = []
        try:
            entries = os.scandir(self.directory)
        except OSError as error:
            raise Rejection('storage', '交接账本暂不可读', status=500) from error
        with entries:
            names = [entry.name for entry in entries
                     if entry.name.endswith('.json') and entry.is_file(follow_symlinks=False)]
        for name in names:
            receipt = self._read(self.directory / name)
            if receipt is not None:
                results.append(receipt)
        results.sort(key=lambda item: (item.get('delivered_at', ''), item.get('delivery_id', '')))
        return results

    def pending(self, inbox):
        """Landed files that have not reached a durable handover result yet."""
        inbox = Path(inbox)
        try:
            entries = os.scandir(inbox)
        except FileNotFoundError:
            return []
        except OSError as error:
            raise Rejection('storage', '接收台架暂不可读', status=500) from error
        items = []
        with entries:
            for entry in entries:
                if not entry.name.endswith(STABLE_EXTENSION) or entry.name.startswith('.'):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                items.append({'name': entry.name, 'bytes': stat.st_size,
                              'changed_at': int(stat.st_mtime_ns) // 1_000_000})
        items.sort(key=lambda item: item['name'])
        return items
