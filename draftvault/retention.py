"""Retention: max age, then a hard size cap with oldest-first eviction."""
from __future__ import annotations

import time
from dataclasses import dataclass

from .store import Vault


@dataclass
class PruneReport:
    aged_out: int = 0
    evicted_for_size: int = 0
    bytes_freed: int = 0
    stored_bytes_after: int = 0


def enforce(vault: Vault, *, max_age_days: float, max_total_bytes: int,
            keep_latest: bool = True, now: float | None = None) -> PruneReport:
    now = time.time() if now is None else now
    report = PruneReport()
    db = vault.db

    latest_ids = {r[0] for r in db.execute("SELECT MAX(id) FROM versions GROUP BY path_key")}

    # 1. Age.
    cutoff = now - max_age_days * 86400
    old = [r[0] for r in db.execute("SELECT id FROM versions WHERE captured_at < ?", (cutoff,))]
    if keep_latest:
        old = [i for i in old if i not in latest_ids]
    report.aged_out = vault.delete_versions(old)
    report.bytes_freed += vault.gc_blobs()

    # 2. Size cap. Evict oldest non-latest versions first; latest copies go last.
    total = vault.total_stored_bytes()
    if total > max_total_bytes:
        rows = db.execute(
            "SELECT v.id, v.hash, b.stored_size FROM versions v JOIN blobs b ON b.hash=v.hash"
            " ORDER BY v.captured_at ASC, v.id ASC").fetchall()
        refs: dict[str, int] = {}
        for _id, h, _s in rows:
            refs[h] = refs.get(h, 0) + 1
        ordered = [r for r in rows if r[0] not in latest_ids] + [r for r in rows if r[0] in latest_ids]
        victims: list[int] = []
        for vid, h, stored in ordered:
            if total <= max_total_bytes:
                break
            victims.append(vid)
            refs[h] -= 1
            if refs[h] == 0:
                total -= stored
        report.evicted_for_size = vault.delete_versions(victims)
        report.bytes_freed += vault.gc_blobs()

    report.stored_bytes_after = vault.total_stored_bytes()
    return report
