"""Polling watcher for configured folders.

Polling (not filesystem events) is deliberate for the MVP: it is robust across network
shares, OneDrive folders and sleep/resume, and a 30s pass over Desktop/Documents/Downloads
is cheap. An event source can be layered on later to trigger scans sooner.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .config import Config
from .platform_win import is_cloud_placeholder
from .store import FileReadError, Vault, Version, path_key

log = logging.getLogger(__name__)


def is_temp_or_lock(name: str) -> bool:
    """Office owner/lock files and editor temp files we must never capture."""
    low = name.lower()
    return (
        low.startswith("~$")            # Office owner file: ~$Budget.xlsx
        or low.startswith(".~lock.")    # LibreOffice lock
        or low.startswith("~wr")        # Word temp: ~WRL0001.tmp, ~WRD...
        or low.endswith(".tmp")
        or low.endswith(".dvtmp")
        or low.endswith(".crdownload")
        or low.endswith(".partial")
        or (low.startswith("~") and "." not in low)  # Excel temp files with no extension
    )


@dataclass
class _Pending:
    sig: tuple[int, int]
    since: float


class Scanner:
    def __init__(self, cfg: Config, vault: Vault, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.vault = vault
        self.clock = clock
        self.exts = cfg.normalized_extensions()
        self.exclude_dirs = {d.lower() for d in cfg.exclude_dirs}
        self.vault_key = path_key(str(vault.root))
        self._pending: dict[str, _Pending] = {}
        self._too_big_warned: set[str] = set()
        # Seed from the index so a restart doesn't re-read every file.
        self._seen: dict[str, tuple[int, float | None]] = vault.latest_watch_signatures()

    def _excluded_path(self, full: str) -> bool:
        return any(fnmatch.fnmatch(full.lower(), g.lower()) for g in self.cfg.exclude_globs)

    def iter_candidates(self) -> Iterator[tuple[str, os.stat_result]]:
        for root in self.cfg.watch_dirs:
            if not os.path.isdir(root):
                continue
            for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
                dirnames[:] = [
                    d for d in dirnames
                    if d.lower() not in self.exclude_dirs
                    and not path_key(os.path.join(dirpath, d)).startswith(self.vault_key)
                    and not d.startswith(".")
                ]
                for name in filenames:
                    if is_temp_or_lock(name):
                        continue
                    if os.path.splitext(name)[1].lower() not in self.exts:
                        continue
                    full = os.path.join(dirpath, name)
                    if self._excluded_path(full):
                        continue
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    if is_cloud_placeholder(st):  # don't force OneDrive downloads
                        continue
                    yield full, st

    def forget(self, path_keys) -> None:
        """Drop files from the 'already backed up' cache so the next pass captures them again.

        Called after retention removes a file's newest backup; without this the scanner
        would keep treating the file as saved until its content changed.
        """
        for key in path_keys:
            self._seen.pop(key, None)
            self._pending.pop(key, None)

    def resync(self) -> None:
        """Forget every file whose backups are gone from the vault."""
        backed_up = self.vault.latest_watch_signatures()
        self.forget([k for k in self._seen if k not in backed_up])

    def scan_once(self) -> list[Version]:
        now = self.clock()
        captured: list[Version] = []
        live: set[str] = set()
        for full, st in self.iter_candidates():
            key = path_key(full)
            live.add(key)
            seen = self._seen.get(key)
            if seen and seen[0] == st.st_size and seen[1] == st.st_mtime:
                self._pending.pop(key, None)
                continue
            if st.st_size > self.cfg.max_file_bytes:
                if key not in self._too_big_warned:
                    log.info("Skipping %s: %d bytes exceeds per-file limit", full, st.st_size)
                    self._too_big_warned.add(key)
                continue
            sig = (st.st_size, st.st_mtime_ns)
            pend = self._pending.get(key)
            if pend is None or pend.sig != sig:
                self._pending[key] = _Pending(sig, now)
                if self.cfg.settle_seconds > 0:
                    continue
                pend = self._pending[key]
            if now - pend.since < self.cfg.settle_seconds:
                continue
            try:
                v = self.vault.add_file(full, source="watch", now=now, retries=2, retry_delay=0.2)
            except FileReadError as exc:
                log.debug("Will retry %s next pass: %s", full, exc)
                continue
            self._pending.pop(key, None)
            self._seen[key] = (st.st_size, st.st_mtime)
            if v is not None:
                captured.append(v)
        # Forget pending entries for files that disappeared.
        for key in list(self._pending):
            if key not in live:
                del self._pending[key]
        return captured
