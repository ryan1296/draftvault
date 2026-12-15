"""Retention: max age, then a hard size cap with oldest-first eviction.

The size cap never deletes the newest backup of a file that still exists on disk. If the
cap can't be met without doing that, the cap is left exceeded and a warning is logged, so
an undersized cap degrades to "fewer old versions" rather than "unprotected files".
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Callable

from .store import Vault

log = logging.getLogger(__name__)


@dataclass
class PruneReport:
    aged_out: int = 0
    evicted_for_size: int = 0
    bytes_freed: int = 0
    stored_bytes_after: int = 0
    protected_current: int = 0      # newest copies of on-disk files the size cap kept
    cap_unmet: bool = False         # True when the cap could not be met without them
    over_cap_bytes: int = 0
    lost_latest: list[str] = field(default_factory=list)  # path_keys left with no backup


def _latest_by_path(vault: Vault) -> dict[int, tuple[str, str]]:
    """version id -> (path, path_key) for the newest version of every path."""
    return {vid: (path, pk) for vid, path, pk in vault.db.execute(
        "SELECT v.id, v.path, v.path_key FROM versions v JOIN ("
        "  SELECT path_key, MAX(id) AS mid FROM versions GROUP BY path_key"
        ") m ON v.id = m.mid")}


def enforce(vault: Vault, *, max_age_days: float, max_total_bytes: int,
            keep_latest: bool = True, now: float | None = None,
            path_exists: Callable[[str], bool] = os.path.isfile) -> PruneReport:
    now = time.time() if now is None else now
    report = PruneReport()
    db = vault.db
    lost: set[str] = set()

    latest = _latest_by_path(vault)
    latest_ids = set(latest)

    # 1. Age.
    cutoff = now - max_age_days * 86400
    old = [r[0] for r in db.execute("SELECT id FROM versions WHERE captured_at < ?", (cutoff,))]
    if keep_latest:
        old = [i for i in old if i not in latest_ids]
    report.aged_out = vault.delete_versions(old)
    lost |= {latest[i][1] for i in old if i in latest}
    report.bytes_freed += vault.gc_blobs()

    # 2. Size cap. Evict oldest non-latest versions first, then newest copies of files
    #    that no longer exist on disk. Never the newest copy of a file still on disk.
    total = vault.total_stored_bytes()
    if total > max_total_bytes:
        rows = db.execute(
            "SELECT v.id, v.hash, b.stored_size FROM versions v JOIN blobs b ON b.hash=v.hash"
            " ORDER BY v.captured_at ASC, v.id ASC").fetchall()
        row_ids = {r[0] for r in rows}
        protected = {vid for vid in latest_ids
                     if vid in row_ids and path_exists(latest[vid][0])}
        report.protected_current = len(protected)
        refs: dict[str, int] = {}
        for _id, h, _s in rows:
            refs[h] = refs.get(h, 0) + 1
        ordered = ([r for r in rows if r[0] not in latest_ids]
                   + [r for r in rows if r[0] in latest_ids and r[0] not in protected])
        victims: list[int] = []
        for vid, h, stored in ordered:
            if total <= max_total_bytes:
                break
            victims.append(vid)
            refs[h] -= 1
            if refs[h] == 0:
                total -= stored
        report.evicted_for_size = vault.delete_versions(victims)
        lost |= {latest[v][1] for v in victims if v in latest}
        report.bytes_freed += vault.gc_blobs()

    report.lost_latest = sorted(lost)
    report.stored_bytes_after = vault.total_stored_bytes()
    if report.stored_bytes_after > max_total_bytes:
        report.cap_unmet = True
        report.over_cap_bytes = report.stored_bytes_after - max_total_bytes
        log.warning(
            "Storage cap of %d bytes can't be met: the newest backups of %d file(s) still on "
            "disk need %d bytes (%d over). Kept them; raise max_total_bytes to stop this warning.",
            max_total_bytes, report.protected_current, report.stored_bytes_after,
            report.over_cap_bytes)
    return report
