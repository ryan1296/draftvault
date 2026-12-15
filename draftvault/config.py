"""Effective configuration: defaults, then a JSON file, then admin policy overrides."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Callable, Mapping

DEFAULT_EXTENSIONS = frozenset({
    # Excel
    ".xlsx", ".xlsm", ".xlsb", ".xls", ".csv",
    # Word
    ".docx", ".docm", ".doc", ".rtf",
    # PowerPoint
    ".pptx", ".pptm", ".ppt",
    # Other corporate formats
    ".pdf", ".vsdx", ".mpp", ".one", ".txt",
})

# Directory names we never descend into while scanning.
DEFAULT_EXCLUDE_DIRS = frozenset({
    "$recycle.bin", "node_modules", ".git", ".svn", "__pycache__", "appdata",
})

_SIZE_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([kmgt]?i?b?)?\s*$", re.IGNORECASE)
_UNITS = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


def parse_size(value: int | float | str) -> int:
    """Parse 5GB / 500 MB / 1.5g / plain bytes into an int byte count (binary units)."""
    if isinstance(value, (int, float)):
        return int(value)
    m = _SIZE_RE.match(value)
    if not m:
        raise ValueError(f"Unrecognized size: {value!r}")
    unit = (m.group(2) or "").lower().replace("i", "").rstrip("b") or ""
    if unit not in _UNITS:
        raise ValueError(f"Unrecognized size unit in {value!r}")
    return int(float(m.group(1)) * _UNITS[unit])


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or Path.home())


def default_vault_dir() -> str:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return str(Path(local) / "DraftVault")
    return str(_home() / ".draftvault")


def default_watch_dirs() -> list[str]:
    home = _home()
    return [str(home / name) for name in ("Desktop", "Documents", "Downloads")]


@dataclass
class Config:
    watch_dirs: list[str] = field(default_factory=default_watch_dirs)
    extensions: list[str] = field(default_factory=lambda: sorted(DEFAULT_EXTENSIONS))
    exclude_dirs: list[str] = field(default_factory=lambda: sorted(DEFAULT_EXCLUDE_DIRS))
    exclude_globs: list[str] = field(default_factory=list)
    vault_dir: str = field(default_factory=default_vault_dir)
    max_age_days: float = 14.0
    max_total_bytes: int = 5 * 1024**3
    max_file_bytes: int = 200 * 1024**2
    keep_latest: bool = True
    scan_interval_s: float = 30.0
    settle_seconds: float = 3.0
    autorecover_enabled: bool = True
    autorecover_interval_s: float = 60.0
    com_snapshot_enabled: bool = True
    com_interval_s: float = 120.0
    com_min_interval_per_doc_s: float = 300.0
    close_hook_enabled: bool = True
    retention_interval_s: float = 900.0
    encrypt: bool = True
    low_priority: bool = True

    def normalized_extensions(self) -> frozenset[str]:
        return frozenset(e.lower() if e.startswith(".") else "." + e.lower() for e in self.extensions)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


_SIZE_FIELDS = {"max_total_bytes", "max_file_bytes"}


def _coerce(name: str, value: Any, current: Any) -> Any:
    if name in _SIZE_FIELDS:
        return parse_size(value)
    if isinstance(current, bool):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        return bool(value)
    if isinstance(current, float):
        return float(value)
    if isinstance(current, int):
        return int(value)
    if isinstance(current, list):
        if isinstance(value, str):
            # Registry REG_SZ lists use ';' separators.
            return [v.strip() for v in value.split(";") if v.strip()]
        return list(value)
    return value


def apply_overrides(cfg: Config, overrides: Mapping[str, Any], source: str = "") -> Config:
    known = {f.name for f in fields(Config)}
    for key, value in overrides.items():
        if key not in known:
            raise ValueError(f"Unknown config key {key!r} in {source or 'overrides'}")
        setattr(cfg, key, _coerce(key, value, getattr(cfg, key)))
    return cfg


def load_config(
    path: str | os.PathLike | None = None,
    policy_reader: Callable[[], Mapping[str, Any]] | None = None,
) -> Config:
    """Build the effective config.

    Order: built-in defaults, then the JSON file (user or deployed), then admin policy
    (HKLM/HKCU Software\\Policies\\DraftVault on Windows). Policy always wins.
    """
    cfg = Config()
    if path and Path(path).exists():
        with open(path, "r", encoding="utf-8") as fh:
            apply_overrides(cfg, json.load(fh), str(path))
    if policy_reader is None:
        from .platform_win import read_policy  # local import keeps Linux tests simple
        policy_reader = read_policy
    apply_overrides(cfg, policy_reader() or {}, "policy")
    return expand_paths(cfg)


def expand_paths(cfg: Config) -> Config:
    """Expand %USERPROFILE% / $HOME style variables in path settings."""
    cfg.watch_dirs = [os.path.expanduser(os.path.expandvars(d)) for d in cfg.watch_dirs]
    cfg.vault_dir = os.path.expanduser(os.path.expandvars(cfg.vault_dir))
    return cfg
