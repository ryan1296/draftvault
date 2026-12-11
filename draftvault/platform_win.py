"""Windows-only shims (registry policy, DPAPI, file attributes). Safe to import anywhere."""
from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

IS_WINDOWS = sys.platform == "win32"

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
