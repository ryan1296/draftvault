"""Catch the "Don't Save" click: snapshot a dirty document the moment Office starts closing it.

Office raises WorkbookBeforeClose (Excel), DocumentBeforeClose (Word) and
PresentationBeforeClose (PowerPoint) before it shows the save prompt [W]. The agent subscribes
to those events out-of-process through COM, so no add-in has to be installed. If the user then
clicks "Don't Save", the copy we just took is the last state of their work.

UNVERIFIED on real Office [U]: that calling SaveCopyAs / WordOpenXML from inside the event
callback is allowed (out-of-process callbacks are synchronous; Office may reject re-entrant
calls), and how long a large workbook delays the close. Falls back silently if rejected; the
periodic snapshotter still bounds the loss.
"""
from __future__ import annotations

import logging
import tempfile
import time
from pathlib import Path
from typing import Callable

from .office_com import (OfficeBusy, OpenDocument, Win32OfficeProvider, _ExcelDoc,
                         _PowerPointDoc, _WordDoc, virtual_path)
from .store import Vault, Version

log = logging.getLogger(__name__)


class BeforeCloseHandler:
    def __init__(self, vault: Vault, workdir: str | None = None,
                 clock: Callable[[], float] = time.time,
                 max_seconds: float = 10.0):
        self.vault = vault
        self.workdir = workdir or tempfile.mkdtemp(prefix="draftvault-close-")
        self.clock = clock
        self.max_seconds = max_seconds  # log slow captures so we can tune size limits

    def on_before_close(self, doc: OpenDocument) -> Version | None:
        try:
            if not doc.dirty:
                return None
        except Exception:
            return None
        start = time.monotonic()
        try:
            data, ext = doc.snapshot(self.workdir)
        except OfficeBusy:
            log.info("Office busy during close of %s; relying on periodic snapshot", doc.name)
            return None
        except Exception as exc:
            log.warning("Before-close capture of %s failed: %s", doc.name, exc)
            return None
        elapsed = time.monotonic() - start
        if elapsed > self.max_seconds:
            log.warning("Before-close capture of %s took %.1fs", doc.name, elapsed)
        v = self.vault.add_bytes(virtual_path(doc, ext), data, source="com_snapshot", app=doc.app,
                                 note=f"{Path(doc.name).stem} [closing]", now=self.clock())
        if v:
            log.info("Captured %s as it closed (%d bytes)", doc.name, v.size)
        return v


class Win32CloseWatcher:
    """Attaches COM event sinks to running Office apps. Call attach() periodically (apps come
    and go) and keep calling wait_for_messages() from the agent thread so callbacks are
    delivered."""

    def __init__(self, handler: BeforeCloseHandler, provider: Win32OfficeProvider):
        self.handler = handler
        self.provider = provider
        self._sinks: dict[str, object] = {}
        self._never = None  # unsignaled event handle, so the wait below has a handle to wait on

    def _sink_classes(self):
        handler = self.handler

        class ExcelSink:
            def OnWorkbookBeforeClose(self, Wb, Cancel):
                handler.on_before_close(_ExcelDoc(Wb))

        class WordSink:
            def OnDocumentBeforeClose(self, Doc, Cancel):
                handler.on_before_close(_WordDoc(Doc))

        class PowerPointSink:
            def OnPresentationBeforeClose(self, Pres, Cancel):
                handler.on_before_close(_PowerPointDoc(Pres))

        return ExcelSink, WordSink, PowerPointSink

    def attach(self) -> int:
        import win32com.client

        excel_sink, word_sink, ppt_sink = self._sink_classes()
        targets: list[tuple[str, object, type]] = []
        for xl in self.provider.excel_apps():
            targets.append((f"Excel:{int(xl.Hwnd)}", xl, excel_sink))
        wd = self.provider._app("Word.Application")
        if wd is not None:
            targets.append(("Word", wd, word_sink))
        pp = self.provider._app("PowerPoint.Application")
        if pp is not None:
            targets.append(("PowerPoint", pp, ppt_sink))
        live = set()
        for key, app, sink in targets:
            live.add(key)
            if key not in self._sinks:
                try:
                    self._sinks[key] = win32com.client.WithEvents(app, sink)
                    log.info("Watching %s for closes", key)
                except Exception as exc:
                    log.debug("Could not attach to %s: %s", key, exc)
        for key in list(self._sinks):
            if key not in live:
                del self._sinks[key]  # app exited; drop the stale sink
        return len(self._sinks)

    def wait_for_messages(self, timeout: float) -> None:
        """Sleep until a window message (a COM event from Office) arrives or timeout passes,
        then dispatch what's queued. The thread uses no CPU while it waits, instead of
        waking up 20 times a second to poll."""
        import pythoncom
        import win32event

        if self._never is None:
            self._never = win32event.CreateEvent(None, False, False, None)
        pythoncom.PumpWaitingMessages()
        win32event.MsgWaitForMultipleObjects([self._never], False, max(0, int(timeout * 1000)),
                                             win32event.QS_ALLINPUT)
        pythoncom.PumpWaitingMessages()
