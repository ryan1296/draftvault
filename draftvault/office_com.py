"""Snapshot open, unsaved Office documents through COM, without touching the user's file.

Excel:      Workbook.SaveCopyAs(path)       -> copy on disk, workbook path/dirty flag untouched
PowerPoint: Presentation.SaveCopyAs(path)   -> same
Word:       Document.WordOpenXML            -> Flat OPC string, converted to .docx in-process

Must run in the user's session at the same integrity level as Office (per-user agent, not a
SYSTEM service). GetActiveObject only reaches the first registered instance of each app.
Everything Windows-specific sits behind the OfficeProvider protocol so the logic is testable.
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Protocol

from .flatopc import flat_opc_to_docx
from .platform_win import IS_WINDOWS
from .store import Vault, Version

log = logging.getLogger(__name__)


class OfficeBusy(Exception):
    """The app rejected the call (cell in edit mode, modal dialog). Retry next sweep."""


class OpenDocument(Protocol):
    app: str
    name: str        # window/caption name, e.g. "Book1" or "Budget.xlsx"
    full_name: str   # path on disk, or bare name if never saved
    @property
    def dirty(self) -> bool: ...
    def snapshot(self, workdir: str) -> tuple[bytes, str]: ...  # (bytes, extension)


class OfficeProvider(Protocol):
    def documents(self) -> Iterable[OpenDocument]: ...


def _safe_name(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*]+', "_", name).strip() or "document"


def virtual_path(doc: OpenDocument, ext: str) -> str:
    """Where we index a snapshot. Saved docs keep their real path; never-saved docs get a
    synthetic one so they group sensibly in `list`."""
    if os.path.isabs(doc.full_name) or "\\" in doc.full_name or "/" in doc.full_name:
        return doc.full_name
    stem = Path(doc.name).stem if Path(doc.name).suffix else doc.name
    return os.path.join("<unsaved>", doc.app, _safe_name(stem) + ext)


class ComSnapshotter:
    def __init__(self, vault: Vault, provider: OfficeProvider,
                 min_interval_per_doc_s: float = 300.0,
                 clock: Callable[[], float] = time.time,
                 workdir: str | None = None):
        self.vault = vault
        self.provider = provider
        self.min_interval = min_interval_per_doc_s
        self.clock = clock
        self.workdir = workdir or tempfile.mkdtemp(prefix="draftvault-com-")
        self._last: dict[str, float] = {}

    def sweep(self) -> list[Version]:
        now = self.clock()
        out: list[Version] = []
        try:
            docs = list(self.provider.documents())
        except Exception as exc:  # app not running, RPC server unavailable, etc.
            log.debug("Office enumeration failed: %s", exc)
            return out
        for doc in docs:
            try:
                if not doc.dirty:
                    continue
            except Exception:
                continue
            key = f"{doc.app}|{doc.full_name}"
            if now - self._last.get(key, float("-inf")) < self.min_interval:
                continue
            try:
                data, ext = doc.snapshot(self.workdir)
            except OfficeBusy:
                continue
            except Exception as exc:
                log.warning("Snapshot of %s failed: %s", doc.name, exc)
                continue
            self._last[key] = now
            v = self.vault.add_bytes(virtual_path(doc, ext), data, source="com_snapshot",
                                     app=doc.app, note=Path(doc.name).stem, now=now)
            if v:
                out.append(v)
        return out


# ---- Real Windows implementation (pywin32) ------------------------------------

RPC_E_CALL_REJECTED = -2147418111
VBA_E_IGNORE = -2146777998
EXCEL_BUSY = -2146827284  # 0x800AC472


def _is_busy(exc: Exception) -> bool:
    hr = getattr(exc, "hresult", None) or (exc.args[0] if exc.args else None)
    return hr in (RPC_E_CALL_REJECTED, VBA_E_IGNORE, EXCEL_BUSY)


@dataclass
class _ExcelDoc:
    wb: object
    app: str = "Excel"

    @property
    def name(self) -> str: return str(self.wb.Name)
    @property
    def full_name(self) -> str: return str(self.wb.FullName)
    @property
    def dirty(self) -> bool: return not bool(self.wb.Saved)

    def snapshot(self, workdir: str) -> tuple[bytes, str]:
        ext = Path(self.name).suffix.lower() or ".xlsx"
        dest = Path(workdir) / f"snap{os.getpid()}{ext}"
        try:
            self.wb.SaveCopyAs(str(dest))
        except Exception as exc:
            if _is_busy(exc):
                raise OfficeBusy() from exc
            raise
        try:
            return dest.read_bytes(), ext
        finally:
            dest.unlink(missing_ok=True)


@dataclass
class _PowerPointDoc:
    pres: object
    app: str = "PowerPoint"

    @property
    def name(self) -> str: return str(self.pres.Name)
    @property
    def full_name(self) -> str: return str(self.pres.FullName)
    @property
    def dirty(self) -> bool: return int(self.pres.Saved) == 0  # msoTrue = -1

    def snapshot(self, workdir: str) -> tuple[bytes, str]:
        ext = Path(self.name).suffix.lower() or ".pptx"
        dest = Path(workdir) / f"snap{os.getpid()}{ext}"
        try:
            self.pres.SaveCopyAs(str(dest))
        except Exception as exc:
            if _is_busy(exc):
                raise OfficeBusy() from exc
            raise
        try:
            return dest.read_bytes(), ext
        finally:
            dest.unlink(missing_ok=True)


@dataclass
class _WordDoc:
    doc: object
    app: str = "Word"

    @property
    def name(self) -> str: return str(self.doc.Name)
    @property
    def full_name(self) -> str: return str(self.doc.FullName)
    @property
    def dirty(self) -> bool: return not bool(self.doc.Saved)

    def snapshot(self, workdir: str) -> tuple[bytes, str]:
        try:
            flat = self.doc.WordOpenXML
        except Exception as exc:
            if _is_busy(exc):
                raise OfficeBusy() from exc
            raise
        return flat_opc_to_docx(flat), ".docx"


EXCEL_EXTS = (".xlsx", ".xlsm", ".xlsb", ".xls", ".csv")


def distinct_apps(apps: Iterable[object], key: Callable[[object], object]) -> list[object]:
    """Deduplicate Application objects (several ROT entries can point at one instance)."""
    out, seen = [], set()
    for app in apps:
        if app is None:
            continue
        try:
            k = key(app)
        except Exception:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(app)
    return out


def distinct_docs(docs: Iterable[OpenDocument]) -> list[OpenDocument]:
    out, seen = [], set()
    for d in docs:
        try:
            k = (d.app, d.full_name)
        except Exception:
            continue
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


class Win32OfficeProvider:
    """Enumerates running Excel, Word and PowerPoint.

    GetActiveObject only returns the first registered instance of each app. For Excel, which
    users often run as several instances, we also walk the Running Object Table: each saved
    workbook registers a file moniker there, and its .Application leads to its instance.
    Never-saved workbooks in a second instance are still missed (no moniker) [U].
    """

    def __init__(self) -> None:
        if not IS_WINDOWS:
            raise OSError("COM snapshots require Windows")
        import pythoncom  # noqa: F401  (pywin32)
        import win32com.client  # noqa: F401

    def _app(self, progid: str):
        import win32com.client
        try:
            return win32com.client.GetActiveObject(progid)
        except Exception:
            return None

    def _rot_excel_apps(self) -> list[object]:
        import pythoncom
        import win32com.client
        apps = []
        try:
            rot = pythoncom.GetRunningObjectTable()
            ctx = pythoncom.CreateBindCtx(0)
            for moniker in rot:
                try:
                    name = moniker.GetDisplayName(ctx, None)
                    if not name.lower().endswith(EXCEL_EXTS):
                        continue
                    unk = rot.GetObject(moniker)
                    obj = win32com.client.Dispatch(unk.QueryInterface(pythoncom.IID_IDispatch))
                    apps.append(obj.Application)
                except Exception:
                    continue
        except Exception as exc:
            log.debug("ROT walk failed: %s", exc)
        return apps

    def excel_apps(self) -> list[object]:
        return distinct_apps([self._app("Excel.Application"), *self._rot_excel_apps()],
                             key=lambda a: int(a.Hwnd))

    def documents(self) -> Iterable[OpenDocument]:
        import pythoncom
        pythoncom.CoInitialize()
        docs: list[OpenDocument] = []
        for xl in self.excel_apps():
            docs.extend(_ExcelDoc(wb) for wb in xl.Workbooks)
        wd = self._app("Word.Application")
        if wd is not None:
            docs.extend(_WordDoc(d) for d in wd.Documents)
        pp = self._app("PowerPoint.Application")
        if pp is not None:
            docs.extend(_PowerPointDoc(p) for p in pp.Presentations)
        return distinct_docs(docs)
