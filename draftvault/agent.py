"""Background agent: runs the scanner, AutoRecover harvester, COM snapshotter and retention."""
from __future__ import annotations

import logging
import logging.handlers
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import retention
from .autorecover import AutoRecoverHarvester, default_sources
from .config import Config
from .crypto import Codec, KeyProtector, default_protector, load_or_create_key
from .office_com import ComSnapshotter, OfficeProvider
from .platform_win import IS_WINDOWS, background_mode, set_below_normal_priority
from .scanner import Scanner
from .store import Vault

log = logging.getLogger("draftvault")


def open_vault(cfg: Config, protector: KeyProtector | None = None) -> Vault:
    Path(cfg.vault_dir).mkdir(parents=True, exist_ok=True)
    key = load_or_create_key(cfg.vault_dir, protector or default_protector()) if cfg.encrypt else None
    return Vault(cfg.vault_dir, Codec(key))


def setup_logging(cfg: Config, verbose: bool = False) -> None:
    log_dir = Path(cfg.vault_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(log_dir / "agent.log", maxBytes=2_000_000,
                                                   backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)


@dataclass
class _Job:
    name: str
    interval: float
    fn: Callable[[], object]
    next_at: float = 0.0
    background: bool = True  # run in low-priority background mode (disk/CPU heavy work)


@dataclass
class Agent:
    cfg: Config
    vault: Vault
    office: OfficeProvider | None = None
    clock: Callable[[], float] = time.time
    jobs: list[_Job] = field(default_factory=list)
    close_watcher: object | None = None

    def __post_init__(self) -> None:
        self.scanner = Scanner(self.cfg, self.vault, clock=self.clock)
        self.jobs.append(_Job("scan", self.cfg.scan_interval_s, self._scan))
        if self.cfg.autorecover_enabled:
            self.harvester = AutoRecoverHarvester(self.vault, default_sources(), clock=self.clock)
            self.jobs.append(_Job("autorecover", self.cfg.autorecover_interval_s, self.harvester.sweep))
        if self.cfg.com_snapshot_enabled:
            provider = self.office
            if provider is None and IS_WINDOWS:
                try:
                    from .office_com import Win32OfficeProvider
                    provider = Win32OfficeProvider()
                except Exception as exc:
                    log.warning("COM snapshots disabled: %s", exc)
            if provider is not None:
                self.snapshotter = ComSnapshotter(self.vault, provider,
                                                  self.cfg.com_min_interval_per_doc_s, clock=self.clock)
                self.jobs.append(_Job("com", self.cfg.com_interval_s, self.snapshotter.sweep))
            if self.cfg.close_hook_enabled and IS_WINDOWS and provider is not None:
                try:
                    from .close_hook import BeforeCloseHandler, Win32CloseWatcher
                    self.close_watcher = Win32CloseWatcher(
                        BeforeCloseHandler(self.vault, clock=self.clock), provider)  # type: ignore[arg-type]
                    self.jobs.append(_Job("close_hooks", self.cfg.com_interval_s, self.close_watcher.attach,
                                          background=False))
                except Exception as exc:
                    log.warning("Close hooks disabled: %s", exc)
        self.jobs.append(_Job("retention", self.cfg.retention_interval_s, self.prune))

    def _scan(self):
        got = self.scanner.scan_once()
        if got:
            log.info("Captured %d file version(s)", len(got))
        return got

    def prune(self) -> retention.PruneReport:
        rep = retention.enforce(self.vault, max_age_days=self.cfg.max_age_days,
                                max_total_bytes=self.cfg.max_total_bytes,
                                keep_latest=self.cfg.keep_latest, now=self.clock())
        if rep.aged_out or rep.evicted_for_size:
            # Anything that lost its last backup gets captured again on the next scan.
            self.scanner.resync()
            log.info("Retention: %d aged out, %d evicted for size, %d bytes freed",
                     rep.aged_out, rep.evicted_for_size, rep.bytes_freed)
        return rep

    def run_due(self) -> dict[str, object]:
        """Run every job whose time has come. Errors are logged, never fatal. Heavy jobs run
        together inside one background-mode block so the user's apps get priority."""
        now = self.clock()
        due = [job for job in self.jobs if now >= job.next_at]
        results: dict[str, object] = {}

        def run(job: _Job) -> None:
            try:
                results[job.name] = job.fn()
            except Exception:
                log.exception("Job %s failed", job.name)
            job.next_at = now + job.interval

        heavy = [j for j in due if j.background]
        if heavy:
            if self.cfg.low_priority:
                with background_mode():
                    for job in heavy:
                        run(job)
            else:
                for job in heavy:
                    run(job)
        for job in due:
            if not job.background:
                run(job)
        return results

    def run_all_now(self) -> dict[str, object]:
        for job in self.jobs:
            job.next_at = 0.0
        return self.run_due()

    def run_forever(self, stop: threading.Event | None = None, tick: float = 1.0) -> None:
        stop = stop or threading.Event()
        if self.cfg.low_priority:
            set_below_normal_priority()
        log.info("DraftVault agent started; watching %s", ", ".join(self.cfg.watch_dirs))
        # Close events only arrive while we dispatch COM messages; the watcher's wait sleeps
        # until one arrives (or tick passes), so an idle agent wakes about once a second.
        wait = getattr(self.close_watcher, "wait_for_messages", None)
        while not stop.is_set():
            self.run_due()
            if wait is None:
                stop.wait(tick)
            else:
                wait(tick)
        log.info("DraftVault agent stopped")
