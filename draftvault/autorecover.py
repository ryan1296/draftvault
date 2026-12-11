"""Harvest Office AutoRecover and "Recover Unsaved Documents" files before Office purges them.

Facts: Word keeps AutoRecover data under %APPDATA%\\Microsoft\\Word and unsaved new docs under
%LOCALAPPDATA%\\Microsoft\\Office\\UnsavedFiles. Excel and PowerPoint use their own folders under
%APPDATA%\\Microsoft\\<App>. Exact registry value names for custom AutoRecover paths vary by
version and are marked UNVERIFIED below; they are best-effort extras on top of the defaults.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Callable, Mapping

from .platform_win import read_registry_string
from .scanner import is_temp_or_lock
from .store import FileReadError, Vault, Version

log = logging.getLogger(__name__)


@dataclass
class RecoverySource:
    app: str
    folder: str
    patterns: tuple[str, ...]
    recursive: bool = False


# UNVERIFIED value names; checked on a real Office 16 install before GA.
REGISTRY_OVERRIDES = (
    ("Word", r"Software\Microsoft\Office\16.0\Word\Options", "AUTOSAVE-PATH",
     ("*.asd", "*.wbk", "*.docx")),
    ("Excel", r"Software\Microsoft\Office\16.0\Excel\Options", "AutoRecoverPath",
     ("*.xlsb", "*.xlsx", "*.xls")),
    ("PowerPoint", r"Software\Microsoft\Office\16.0\PowerPoint\Options", "PathToAutoRecoveryInfo",
     ("*.pptx", "*.ppt")),
)


def default_sources(env: Mapping[str, str] | None = None,
                    registry: Callable[[str, str, str], str | None] = read_registry_string
                    ) -> list[RecoverySource]:
    env = os.environ if env is None else env
    out: list[RecoverySource] = []
    appdata = env.get("APPDATA")
    local = env.get("LOCALAPPDATA")
    if appdata:
        ms = Path(appdata) / "Microsoft"
        out.append(RecoverySource("Word", str(ms / "Word"), ("*.asd", "*.wbk"), recursive=False))
        out.append(RecoverySource("Excel", str(ms / "Excel"), ("*.xlsb", "*.xlsx", "*.xls"), recursive=True))
        out.append(RecoverySource("PowerPoint", str(ms / "PowerPoint"), ("*.pptx", "*.ppt"), recursive=True))
    if local:
        out.append(RecoverySource("Office", str(Path(local) / "Microsoft" / "Office" / "UnsavedFiles"),
                                  ("*.asd", "*.xlsb", "*.xlsx", "*.pptx", "*.docx"), recursive=False))
    known = {os.path.normcase(s.folder) for s in out}
    for app, key, value, patterns in REGISTRY_OVERRIDES:
        custom = registry("HKEY_CURRENT_USER", key, value)
        if custom and os.path.normcase(custom) not in known:
            out.append(RecoverySource(app, custom, patterns, recursive=True))
            known.add(os.path.normcase(custom))
    return out


_PREFIXES = re.compile(r"^(autorecovery save of |wrl\d+|~ar)", re.IGNORECASE)
_EXCEL_FOLDER = re.compile(r"^(.*?)\(\(autorecovered-\d+\)\)$", re.IGNORECASE)
_TRAILING_ID = re.compile(r"_\d+$")


def guess_document_name(path: str) -> str:
    """Best-effort original document name from an AutoRecover file path."""
    p = PureWindowsPath(path) if "\\" in path else Path(path)
    parent = _EXCEL_FOLDER.match(p.parent.name)
    if parent:
        return parent.group(1).strip()
    stem = _PREFIXES.sub("", p.stem).strip()
    stem = _TRAILING_ID.sub("", stem)
    return stem or p.stem


class AutoRecoverHarvester:
    def __init__(self, vault: Vault, sources: list[RecoverySource],
                 clock: Callable[[], float] = time.time):
        self.vault = vault
        self.sources = sources
        self.clock = clock
        self._seen: dict[str, tuple[int, int]] = {}

    def _files(self, src: RecoverySource):
        root = Path(src.folder)
        if not root.is_dir():
            return
        it = root.rglob("*") if src.recursive else root.iterdir()
        for p in it:
            try:
                if not p.is_file() or (is_temp_or_lock(p.name) and p.suffix.lower() != ".asd"):
                    continue
            except OSError:
                continue
            if any(fnmatch.fnmatch(p.name.lower(), pat) for pat in src.patterns):
                yield p

    def sweep(self) -> list[Version]:
        now = self.clock()
        out: list[Version] = []
        for src in self.sources:
            for p in self._files(src):
                try:
                    st = p.stat()
                except OSError:
                    continue
                sig = (st.st_size, st.st_mtime_ns)
                key = str(p)
                if self._seen.get(key) == sig:
                    continue
                try:
                    v = self.vault.add_file(str(p), source="autorecover", app=src.app,
                                            note=guess_document_name(str(p)), now=now,
                                            retries=2, retry_delay=0.2)
                except FileReadError as exc:
                    log.debug("AutoRecover file busy, retry next sweep: %s (%s)", p, exc)
                    continue
                self._seen[key] = sig
                if v:
                    out.append(v)
        return out
