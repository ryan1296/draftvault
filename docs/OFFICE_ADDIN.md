# Unsaved-work capture: design and test status

What's built, what's designed, and what can't be proven until it runs on a real Windows + Office box.

## Layer 1: AutoRecover harvester (built, `draftvault/autorecover.py`)
Copies files out of Office's own crash-recovery folders as they appear, before Office overwrites or purges them.

| App | Folder | Files |
|---|---|---|
| Word | `%APPDATA%\Microsoft\Word` | `*.asd`, `*.wbk` |
| Excel | `%APPDATA%\Microsoft\Excel\<Name>((Autorecovered-N))\` | `*.xlsb` |
| PowerPoint | `%APPDATA%\Microsoft\PowerPoint` | `*.pptx` |
| All | `%LOCALAPPDATA%\Microsoft\Office\UnsavedFiles` | never-saved docs closed with "Don't Save" |

Custom paths set in Office options are read from HKCU (value names unverified, see code). Granularity equals the AutoRecover interval (10 min default). If IT disabled AutoRecover by GPO, this layer captures nothing; the agent should log that.

Tested here: discovery, name recovery (`AutoRecovery save of Memo.asd` becomes "Memo"), change detection, dedup. Not tested: real Office file naming across 2016/2019/365 builds.

## Layer 2: COM side copies of open dirty documents (built, `draftvault/office_com.py`)
Every 2 minutes the per-user agent attaches to running Excel, Word and PowerPoint and, for each document with unsaved changes (at most once per 5 min per doc), writes a side copy:
- Excel `Workbook.SaveCopyAs`, PowerPoint `Presentation.SaveCopyAs`: copy on disk, user's file path and dirty flag untouched.
- Word has no SaveCopyAs, so we read `Document.WordOpenXML` (Flat OPC) and rebuild a real `.docx` in-process (`flatopc.py`, deterministic so unchanged docs dedup).
- Never-saved docs index under `<unsaved>\<App>\Book1.xlsx`; restores land in `Desktop\DraftVault Recovered`.

Tested here: dirty/clean filtering, per-doc interval, busy retry, dedup, provider failure, Flat OPC conversion. Not testable here, needs a Windows box **[U]**:
1. `GetActiveObject` only returns the first instance per app; users with two Excel instances lose coverage on the second. Fix later via ROT enumeration (`pythoncom.GetRunningObjectTable`) of workbook monikers.
2. `SaveCopyAs` on large workbooks may freeze Excel for a second or more. Need timing on 20 to 100 MB files and probably a size ceiling.
3. Calls fail while a cell is in edit mode or a dialog is open (mapped to `OfficeBusy`, retried). Confirm the HRESULTs.
4. Excel `SaveCopyAs` on a macro workbook (`.xlsm`) and on unsaved `Book1`: confirm output format matches the extension we assign.
5. Protected View / IRM-protected docs: expect failures; confirm they're skipped cleanly.
6. Agent must run in the user's session at medium integrity. If Office runs elevated, COM attach fails.

## Layer 3: catching the "Don't Save" click itself (built, `draftvault/close_hook.py`, unverified)
The agent subscribes to `WorkbookBeforeClose`, `DocumentBeforeClose` and `PresentationBeforeClose` through COM events from outside Office (pywin32 `WithEvents`), so no add-in is installed. When one fires on a dirty document, it takes the same side copy as Layer 2 before the save prompt appears. The agent loop sleeps in `MsgWaitForMultipleObjects` and dispatches COM messages the moment one arrives, so callbacks are prompt without polling; an idle agent wakes about once a second. Event handling is tested here with fakes; whether Office allows the copy call from inside the callback is the top item on the Windows test plan **[U]**. If it doesn't, the add-in options below are the fallback.

Layer 2 also now walks the Running Object Table, so saved workbooks in a second Excel instance are covered. Never-saved workbooks in a second instance still aren't **[U]**.

### Fallback if out-of-process events don't work

**Option A, VSTO add-in (C#).**
- Word `Application.DocumentBeforeClose`, Excel `WorkbookBeforeClose`, PowerPoint `PresentationBeforeClose` fire before the save prompt.
- If the doc is dirty, take the same side copy as Layer 2 (SaveCopyAs / WordOpenXML) and drop it in `%LOCALAPPDATA%\DraftVault\inbox\`; the agent ingests the inbox each pass. No IPC, no network.
- Deploy via the MSI (registry `LoadBehavior=3` under `HKLM\Software\Microsoft\Office\<App>\Addins`). Needs signing.
- Risks **[W]**: Office auto-disables slow COM add-ins (startup > ~1s); keep the add-in to ~50 lines, no work at startup. VSTO is in maintenance mode but still supported on Windows desktop Office.

**Option B, Office.js add-in (web add-in).**
- `Office.context.document.getFileAsync(Office.FileType.Compressed)` returns the whole doc as OOXML slices **[F]** for Word, PowerPoint and Excel.
- Shared runtime + `Office.addin.setStartupBehavior(Office.StartupBehavior.load)` loads it with the document **[W]**, so a timer can snapshot every N minutes.
- Bytes reach the agent through an HTTPS loopback listener (`https://localhost:<port>`) with a cert the MSI trusts; plain HTTP from the add-in page is blocked as mixed content **[I]**.
- No reliable before-close event for Word/Excel in Office.js **[I]**, so it doesn't actually beat Layer 2 on loss window. Advantage is central deployment through the M365 admin center and Mac/web support later.

**Recommendation [I]:** if the out-of-process close hook works on a real box, no add-in is needed for Windows. If Office rejects the call, build Option A. Skip Office.js unless a customer needs Mac.

## PDFs
Saved PDFs: covered by the watcher. Unsaved Acrobat Pro edits: Acrobat IAC (`AcroExch.PDDoc.Save` with copy flag) is the likely route **[W]**; not built. Reader has no automation API.

## Test plan for the first real Windows box
1. `pip install .[windows]`, `draftvault run --verbose`.
2. New Excel workbook, type data, wait 2 min, `draftvault list unsaved`: expect `<unsaved>\Excel\Book1.xlsx`.
3. Open an existing Desktop .docx, edit, immediately close with "Don't Save" (before any periodic snapshot), `draftvault versions <name>`: expect a `[closing]` version. Repeat in Excel and PowerPoint. This is the key test.
4. Kill `EXCEL.EXE` mid-edit, confirm AutoRecover harvest picks up the `.xlsb`.
5. 80 MB workbook: time `SaveCopyAs` UI stall.
