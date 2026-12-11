import heapq
import os
import re
import tempfile
from pathlib import Path
from .codec import decode
from .fault import Rejection
from .limits import MAX_STREAM, MAX_VIEW

KEY = re.compile(r'[0-9a-f]{64}\Z', re.ASCII)


class Vault:
    def __init__(self, home):
        self.home = Path(home)
        self.directory = self.home / 'impressions'
        self.directory.mkdir(parents=True, exist_ok=True)
        # 会签单台账与原件留证共用同一受信本机目录，但各自独立持久化。
        from .signing import SigningLedger
        self.ledger = SigningLedger(self.home)

    def _path(self, key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise Rejection('identity', '原件指纹应为 64 位小写十六进制', status=400)
        return self.directory / (key + '.lrq')

    def stamp(self, verified):
        path = self._path(verified.raw_id)
        fd, temporary = tempfile.mkstemp(prefix='.staging-', dir=self.directory)
        try:
            with os.fdopen(fd, 'wb') as target:
                target.write(verified.raw)
                target.flush()
                os.fsync(target.fileno())
            try:
                os.link(temporary, path)
                fresh = True
            except FileExistsError:
                self.recall(verified.raw_id)
                fresh = False
            directory = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            os.unlink(temporary)
        return fresh

    def recall(self, key):
        path = self._path(key)
        try:
            with path.open('rb') as source:
                raw = source.read(MAX_STREAM + 1)
        except FileNotFoundError as error:
            raise Rejection('missing_original', '留证中没有该原件', status=404) from error
        try:
            original = decode(raw)
            if original.raw_id != key:
                raise Rejection('digest_mismatch', '留证名称与原件指纹不同')
        except Rejection as error:
            raise Rejection('invalid_original', '留证字节已损坏，暂不可取回', status=409) from error
        return original

    def index(self):
        with os.scandir(self.directory) as entries:
            candidates = (entry.name[:-4] for entry in entries
                          if entry.name.endswith('.lrq') and KEY.fullmatch(entry.name[:-4])
                          and entry.is_file(follow_symlinks=False))
            return heapq.nsmallest(MAX_VIEW, candidates)
