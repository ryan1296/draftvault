# DraftVault: product spec and competitive scan

Working name: DraftVault (not trademark-checked). Status: MVP spec, 2026-12-11.
Legend used below: **[F]** established fact, **[W]** widely held view, **[I]** my inference, **[U]** genuinely uncertain, needs a test on real Windows/Office.

## 1. The pitch in one line

A per-user Windows agent that keeps a rolling, local, encrypted history of every Office file and PDF a person touches, including work they never saved, under a hard storage cap, with nothing leaving the machine by default.

## 2. What already exists, and where the gap actually is

Be clear-eyed here: Microsoft already covers more of this than most buyers realize. The product only sells if it fills the gaps below cleanly.

| Tool | What it covers | Where it falls short |
|---|---|---|
| Office AutoSave | Continuous save plus version history **[F]** | Only for files stored in OneDrive or SharePoint **[F]**. Local Desktop files, network shares and files emailed as attachments get nothing. |
| Office AutoRecover | Periodic snapshot (default 10 min) of open docs to `%APPDATA%\Microsoft\<App>\` **[F]** | Built for crashes, not history. One snapshot per doc, overwritten each interval, cleared on a clean close **[F/W]**. Users rarely know where it is. |
| Recover Unsaved Documents | When you close a never-saved doc with "Don't Save", Office keeps a copy in `%LOCALAPPDATA%\Microsoft\Office\UnsavedFiles` **[F]** | Retained about 4 days, then purged **[W]**. Only covers brand-new never-saved docs, not edits to an existing file you discarded. Hard to find. |
| Windows File History | Hourly copies of Desktop and libraries to another drive **[F]** | Needs an external or network target, captures saved files only, hourly granularity, rarely enabled in corporate fleets **[W]**. |
| Windows Previous Versions (VSS) | Restore points on volumes where shadow copies are on **[F]** | Usually off on client Windows, saved files only, coarse. |
| OneDrive / Dropbox version history | Per-save versions in the cloud **[F]** | Only for synced folders, saved files only, data goes to the cloud, which some regulated shops block **[W]**. |
| Endpoint backup (CrashPlan, Druva inSync, Backblaze Business, Acronis) | Continuous or scheduled backup of user files to a server/cloud **[F]** | Saved files only. Priced and sold as DR/backup, heavier to deploy, cloud-first **[W]**. |

**The gap, stated plainly [I]:**
1. **Discarded edits to an existing file.** You open `Budget.xlsx`, work for an hour, click "Don't Save" by accident (or Excel hangs and you kill it). AutoRecover is cleared or stale, AutoSave is off because the file is local, File History never saw those edits. Nothing on the market recovers this cleanly. This is the headline feature.
2. **Fine-grained local history for local files.** Every save of a Desktop file becomes a version you can roll back to, minutes apart, with zero cloud dependency.
3. **Recovering AutoRecover/UnsavedFiles before Office purges them.** We copy those snapshots out as they appear, so the 4-day window and the overwrite-on-interval behavior stop mattering.

If a customer is fully on OneDrive/SharePoint with AutoSave on everywhere, gap 2 mostly closes and gap 1 shrinks. That is the honest objection sales will hear. The answer is: local Desktop and network-share files, attachments opened from Outlook, PDFs, and the "Don't Save" click are still uncovered.

## 3. How unsaved capture can actually work

Three routes, best first for the MVP:

**Route A: External COM snapshots from the agent (MVP choice) [I]**
The agent polls running Office instances through COM and, for any document whose `Saved` flag is false, writes a side copy without touching the user's file:
- Excel: `Workbook.SaveCopyAs(path)` **[F]** writes a copy, leaves the workbook's path and dirty flag alone.
- PowerPoint: `Presentation.SaveCopyAs(path)` **[F]**.
- Word: no SaveCopyAs. Read `Document.WordOpenXML` **[F]** (Flat OPC XML string) and write it to `.xml`, which Word opens directly.
Pros: no add-in to deploy, works with any Office version that exposes COM. Risks **[U]**: `GetActiveObject` only reaches the first registered instance per app; COM calls fail with "busy" while a cell is in edit mode (we retry); `SaveCopyAs` on a 50 MB workbook can stall the UI briefly; the agent must run at the same integrity level as Office (per-user, not a SYSTEM service). Needs testing on a real box.

**Route B: Harvest AutoRecover and UnsavedFiles (MVP, shipped)**
Copy new or changed files out of the known AutoRecover folders and `UnsavedFiles` into the vault before Office deletes them. Paths come from env vars plus the per-app registry overrides (`HKCU\Software\Microsoft\Office\16.0\Word\Options\AUTOSAVE-PATH`-style keys **[U]** on exact value names per app). Zero risk to the user's session, but granularity is limited by the AutoRecover interval, and the user's org may have AutoRecover disabled by GPO.

**Route C: Office add-in (phase 2)**
- Office.js: `Document.getFileAsync(Office.FileType.Compressed)` returns the whole document as OOXML bytes **[F]** for Word, PowerPoint and Excel document types **[F]**. With a shared runtime and `Office.addin.setStartupBehavior(load)` the add-in can load on open and snapshot on a timer **[W]**. Getting bytes to the local agent needs an HTTPS loopback endpoint with a trusted cert, because the add-in page is HTTPS **[I]**. Deployable centrally through the M365 admin center **[F]**.
- VSTO/COM add-in (C#): in-process, hooks `DocumentBeforeClose` so we snapshot right before a "Don't Save" discards changes **[I]**. Most reliable for the headline feature, but VSTO is legacy tech and IT shops dislike COM add-ins that slow Office startup **[W]**.

Recommendation **[I]**: ship A + B in the MVP, plus an out-of-process before-close hook (the agent subscribes to Office's BeforeClose COM events, no add-in). If real-machine tests show Office rejects the copy call inside that event, fall back to a VSTO `BeforeClose` add-in as the paid "zero-loss" tier.

**PDFs.** Saved PDFs are covered by the watcher. Unsaved Acrobat edits: Acrobat Pro exposes IAC/COM (`AcroExch.PDDoc.Save` with a copy flag) **[W]**, Reader does not. Treat unsaved PDF capture as out of scope for MVP.

## 4. Target platform

Windows 10/11 first **[I]**: corporate Office lives there, COM routes only exist there. Mac is a later port (watcher and store are portable; unsaved capture would need AppleScript/JXA).

The agent runs **per user, at logon** (Scheduled Task or Run key), not as a SYSTEM service, because it needs the user's `%APPDATA%`, DPAPI user keys, and same-session COM access.

## 5. Storage model

- Content-addressed blobs: SHA-256 of the file bytes, stored once no matter how many times or paths reference it (dedup across identical saves and copies).
- zlib-compressed, then encrypted (AES-256-GCM). Data key wrapped with Windows DPAPI (CurrentUser scope), so only that Windows user on that machine can read the vault.
- SQLite index: one row per captured version (path, hash, size, mtime, captured_at, source = watch | autorecover | com_snapshot, app).
- Vault lives at `%LOCALAPPDATA%\DraftVault` by default, excluded from its own watch.

## 6. Retention

Two limits, both admin-settable:
- **Max age** (default 14 days): versions older than this are dropped.
- **Max total size** (default 5 GB): oldest versions evicted first until under the cap.
- **Keep-latest guard** (default on): the most recent version of each file survives age pruning, so a file you haven't touched in a month still has one copy. The size cap overrides this guard if it has to.
- Per-file size ceiling (default 200 MB) so one giant export doesn't flush everyone else's history.
- Orphaned blobs are garbage-collected after version eviction.

## 7. Enterprise requirements

| Need | MVP | Later |
|---|---|---|
| Silent install | Python build via PyInstaller; MSI wrapper | Signed MSI, Intune Win32 app package |
| Central config | JSON config file + `HKLM\Software\Policies\DraftVault` registry overrides (GPO/Intune-settable) | ADMX template |
| No cloud by default | Nothing leaves the machine | Optional upload to customer-owned S3/Azure Blob |
| Encryption at rest | AES-GCM with DPAPI-wrapped key | TPM-bound, BitLocker-aware |
| Audit | Local log | Event Log + SIEM forwarding |
| Exclusions | Path globs, extension allowlist | Sensitivity-label aware (skip MIP "Highly Confidential") |

**DLP and privacy, flag this to every buyer [I]:** silently copying every file creates a second copy of sensitive data on the endpoint. That's a real objection from security teams. Mitigations: encrypted at rest and bound to the user, never leaves the machine, honors exclusion paths, short default retention, admin can disable per-folder, and the vault is wiped on uninstall. Because copies sit under the user's own profile, eDiscovery/legal-hold teams may also ask whether vault contents are discoverable; get counsel on that before selling into legal or finance.

## 8. Pricing and positioning sketch [I]

Comps (not verified this session): endpoint backup runs roughly $6 to $10 per device per month; Backblaze Business is around $99 per computer per year.

Position against "lost work," not "backup": the buyer is the IT director tired of "I clicked Don't Save, can you get it back" tickets, and the pitch is ticket reduction and hours of work saved per incident.
- **Team:** $3/user/month, 25-seat minimum, local history plus unsaved capture.
- **Enterprise:** $5/user/month, adds central policy, ADMX, audit, priority support, optional customer-owned storage target.
- Free 30-day pilot on 25 machines with a before/after count of recovery tickets.

## 9. MVP scope (what I'm building now)

1. Python agent: polling watcher for Desktop, Documents, Downloads; extension allowlist; skips Office lock/temp files; debounce; locked-file retry.
2. Content-addressed encrypted store + SQLite index.
3. Retention: max age, max size, keep-latest, per-file ceiling, GC.
4. AutoRecover/UnsavedFiles harvester.
5. COM snapshotter for dirty Excel/Word/PowerPoint docs (Windows only; logic tested here with fakes).
6. CLI: `run`, `scan`, `list`, `versions`, `restore`, `prune`, `stats`, `config`.
7. Tests runnable on Linux; Windows-only parts stubbed behind interfaces.

Out of scope for MVP: tray UI, MSI signing, Mac, PDF unsaved capture, cloud upload, admin console.
