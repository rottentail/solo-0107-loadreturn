"""Receive bench files that land in the local inbox and finish the handover.

The bench writes each spectrum into the inbox atomically (a temporary name
followed by a rename). The intake only claims a file after its size and
modification time have stayed unchanged under its final, visible name for a
complete stability window, so a half-written file is never acknowledged.
Accepted originals are published through the vault and rejected originals are
quarantined; every finished delivery gets one durable receipt. A restart
simply rescans the inbox and continues.
"""
import os
import threading
import time
from pathlib import Path
from .codec import decode
from .fault import Rejection
from .journal import STABLE_EXTENSION, delivery_id

STABLE_WINDOW = 0.2


def _utc_millis():
    return time.time_ns() // 1_000_000


class Intake:
    def __init__(self, vault, journal, poll_seconds=0.05, inbox_dir=None,
                 stable_window=STABLE_WINDOW):
        self.vault = vault
        self.journal = journal
        self.poll_seconds = poll_seconds
        self.stable_window = stable_window
        self.inbox = Path(inbox_dir) if inbox_dir is not None else vault.home / 'inbox'
        self.quarantine = vault.home / 'rejected'
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.quarantine.mkdir(parents=True, exist_ok=True)
        journal.inbox = self.inbox
        # name -> (size, mtime_ns, first_seen_monotonic)
        self._watched = {}
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name='loadreturn-intake', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)

    def _run(self):
        while not self._stop.is_set():
            try:
                self.scan_once()
            except Exception:
                # A transient filesystem error must not end the night shift.
                pass
            self._stop.wait(self.poll_seconds)

    def _landed(self):
        """Visible, complete-named candidates with their current signature."""
        items = []
        with os.scandir(self.inbox) as entries:
            for entry in entries:
                if not entry.name.endswith(STABLE_EXTENSION) or entry.name.startswith('.'):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                items.append((entry.name, stat.st_size, stat.st_mtime_ns))
        return items

    def scan_once(self):
        """Process every file unchanged under its visible name for the window.

        The watch table is rebuilt from visible files on every scan, so a file
        renamed from a hidden temporary name starts a fresh stability window
        instead of inheriting the staging observation.
        """
        now = time.monotonic()
        watched = {}
        processed = []
        for name, size, changed in self._landed():
            signature = (size, changed)
            previous = self._watched.get(name)
            if previous is not None and (previous[0], previous[1]) == signature:
                first_seen = previous[2]
            else:
                first_seen = now
            watched[name] = (size, changed, first_seen)
            if now - first_seen >= self.stable_window:
                if self._claim(name, size, changed):
                    processed.append(name)
        self._watched = watched
        return processed

    def drain(self, timeout=10):
        """Wait until no landed file remains, used by the local verifications."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.scan_once()
            if not self._landed():
                return True
            time.sleep(self.poll_seconds)
        return not self._landed()

    def _claim(self, name, size, changed):
        path = self.inbox / name
        try:
            raw = path.read_bytes()
            stat = path.stat(follow_symlinks=False)
            if stat.st_size != size or stat.st_mtime_ns != changed:
                # The file changed while we read it; wait for the next scan.
                return False
        except FileNotFoundError:
            return False
        except OSError:
            return False
        receipt = {'delivery_id': delivery_id(name, raw), 'source_file': name,
                   'bytes': len(raw), 'delivered_at': _utc_millis()}
        try:
            verified = decode(raw)
        except Rejection as error:
            self._reject(name, path, receipt, error)
            return True
        try:
            fresh = self.vault.stamp(verified)
        except Rejection as error:
            self._reject(name, path, receipt, error)
            return True
        receipt.update(state='accepted', fixture=verified.record.fixture,
                       original_id=verified.raw_id, trace_id=verified.trace_id,
                       registered=fresh)
        self.journal.record(receipt)
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return True

    def _reject(self, name, path, receipt, error):
        target_name = name
        counter = 1
        stem, suffix = os.path.splitext(name)
        while (self.quarantine / target_name).exists():
            target_name = f'{stem}-{counter}{suffix}'
            counter += 1
        try:
            os.replace(path, self.quarantine / target_name)
        except OSError:
            target_name = None
        reason = {'code': error.code, 'message': str(error)}
        if error.offset is not None:
            reason['offset'] = error.offset
        receipt.update(state='rejected', reason=reason)
        if target_name is not None:
            receipt['quarantined_as'] = target_name
        self.journal.record(receipt)
