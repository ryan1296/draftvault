"""Windows-only shims (registry policy, DPAPI, file attributes). Safe to import anywhere."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
from contextlib import contextmanager
from typing import Any, Iterator

IS_WINDOWS = sys.platform == "win32"

log = logging.getLogger(__name__)

POLICY_KEY = r"Software\Policies\DraftVault"

# File attributes that mean "cloud placeholder": reading would force a download.
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x00040000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x00400000
PLACEHOLDER_MASK = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS


def is_cloud_placeholder(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & PLACEHOLDER_MASK)


def read_policy() -> dict[str, Any]:
    """Read admin policy values. HKCU first, then HKLM so machine policy wins."""
    if not IS_WINDOWS:
        return {}
    import winreg

    out: dict[str, Any] = {}
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, POLICY_KEY) as key:
                i = 0
                while True:
                    try:
                        name, value, _type = winreg.EnumValue(key, i)
                    except OSError:
                        break
                    out[name] = value
                    i += 1
        except OSError:
            continue
    return out


def read_registry_string(hive_name: str, subkey: str, value_name: str) -> str | None:
    if not IS_WINDOWS:
        return None
    import winreg

    hive = getattr(winreg, hive_name)
    try:
        with winreg.OpenKey(hive, subkey) as key:
            value, _ = winreg.QueryValueEx(key, value_name)
            return os.path.expandvars(str(value)) if value else None
    except OSError:
        return None


# ---- DPAPI (CurrentUser scope) -------------------------------------------------

class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DataBlob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def dpapi_protect(data: bytes, entropy: bytes = b"DraftVault") -> bytes:
    if not IS_WINDOWS:
        raise OSError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    out = _DataBlob()
    if not crypt32.CryptProtectData(ctypes.byref(_blob(data)), None, ctypes.byref(_blob(entropy)),
                                    None, None, 0x1, ctypes.byref(out)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


def dpapi_unprotect(data: bytes, entropy: bytes = b"DraftVault") -> bytes:
    if not IS_WINDOWS:
        raise OSError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    out = _DataBlob()
    if not crypt32.CryptUnprotectData(ctypes.byref(_blob(data)), None, ctypes.byref(_blob(entropy)),
                                      None, None, 0x1, ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(out.pbData)


# ---- process priority ---------------------------------------------------------

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
PROCESS_MODE_BACKGROUND_BEGIN = 0x00100000
PROCESS_MODE_BACKGROUND_END = 0x00200000


def _set_priority_class(flag: int) -> bool:
    if not IS_WINDOWS:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ok = bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), flag))
    if not ok:
        log.debug("SetPriorityClass(0x%x) failed: %d", flag, ctypes.get_last_error())
    return ok


def set_below_normal_priority() -> bool:
    """Let foreground apps win CPU contention. Close-event callbacks still run promptly
    because they need almost no CPU."""
    return _set_priority_class(BELOW_NORMAL_PRIORITY_CLASS)


@contextmanager
def background_mode() -> Iterator[None]:
    """Windows background processing mode for the duration of a block: lowest CPU, disk
    I/O and memory-page priority, so scans and backups yield to whatever the user is doing.
    No-op elsewhere."""
    entered = _set_priority_class(PROCESS_MODE_BACKGROUND_BEGIN)
    try:
        yield
    finally:
        if entered:
            _set_priority_class(PROCESS_MODE_BACKGROUND_END)
