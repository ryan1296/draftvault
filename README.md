# DraftVault

Rolling local version history for Office files and PDFs, including work nobody saved. Per-user Windows agent, encrypted local vault, hard storage cap, nothing leaves the machine.

## What it does
- **Watches** Desktop, Documents and Downloads (configurable) for Excel, Word, PowerPoint, PDF, Visio, Project, CSV and text files. Every change becomes a version.
- **Captures unsaved work** two ways: copies Office AutoRecover / UnsavedFiles snapshots before Office purges them, and takes side copies of open documents with unsaved changes via COM (Excel/PowerPoint `SaveCopyAs`, Word `WordOpenXML`).
- **Stores** each unique file content once (content-addressed, dedup across saves and copies), zlib-compressed and AES-256-GCM encrypted, key bound to the Windows user via DPAPI. SQLite index.
- **Retains** by age (default 14 days) and total size (default 5 GB), oldest first, keeping the latest copy of each file unless the cap forces it out.
- **Catches "Don't Save"**: subscribes to Office's before-close events (no add-in) and copies a dirty document the instant it starts closing.
- **Restores** next to the original with a dated name; never overwrites unless told to.
- Skips Office lock/temp files, OneDrive cloud-only placeholders (no forced downloads), oversized files, and its own vault.

## Commands
```
draftvault run                 # background agent
draftvault scan                # one capture pass
draftvault list [text]         # files with history
draftvault versions <path|text>
draftvault restore <id> [--to PATH] [--overwrite]
draftvault prune | stats | config
```

## Config
Defaults, then `--config file.json`, then admin policy at `HKLM/HKCU\Software\Policies\DraftVault` (see `packaging/policy-example.reg`). Keys mirror `draftvault/config.py`.

## Layout
| Module | Role |
|---|---|
| `config.py` | settings, size parsing, policy merge |
| `crypto.py`, `platform_win.py` | AES-GCM codec, DPAPI key wrap, registry, placeholder detection |
| `store.py` | content-addressed vault + SQLite index, restore |
| `retention.py` | age and size-cap eviction, blob GC |
| `scanner.py` | polling folder watcher with settle delay and lock-file filtering |
| `autorecover.py` | Office AutoRecover / UnsavedFiles harvester |
| `office_com.py`, `flatopc.py` | COM snapshots of dirty documents (all Excel instances via ROT); Flat OPC to .docx |
| `close_hook.py` | before-close capture through Office COM events |
| `agent.py`, `cli.py` | scheduler loop, command line |

## Status
- 43 tests pass on Linux (`python -m pytest`). Windows-only code (DPAPI, registry, COM) sits behind interfaces and is exercised with fakes; it has **not** run on real Windows/Office yet. See `docs/OFFICE_ADDIN.md` for the Windows test plan and open risks.
- Docs: `docs/SPEC.md` (spec + competitive scan), `docs/OFFICE_ADDIN.md` (unsaved capture), `docs/ONE_PAGER.md` (sales), `packaging/` (PyInstaller build, WiX MSI source, ADMX policy template, logon task scripts). `.github/workflows/ci.yml` runs the suite on Windows and Linux once the repo is on GitHub.
