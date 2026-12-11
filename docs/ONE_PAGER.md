# DraftVault
### Nobody loses a day's work to "Don't Save" again.

**The problem.** Every IT help desk gets the same ticket: "I closed Excel without saving, can you get it back?" or "I overwrote the good version of the bid." Microsoft's AutoSave only protects files stored in OneDrive or SharePoint. Files on the Desktop, on network shares, and attachments opened from email fall through: AutoRecover is a crash tool that gets cleared, unsaved-file recovery expires in days, and File History is rarely turned on. The work is just gone.

**What DraftVault does.** A lightweight agent on each Windows PC quietly keeps a rolling history of every Excel, Word, PowerPoint and PDF file the user works on, including changes they never saved. Users get any earlier version back in seconds, right next to the original. Nothing is overwritten.

**Why IT and security sign off**
- **Stays on the device.** No cloud upload, no new vendor holding your data.
- **Encrypted** with AES-256 and locked to the Windows user account.
- **Self-limiting.** Fixed storage cap (default 5 GB) and age limit (default 14 days); oldest versions roll off automatically.
- **Centrally managed.** Group Policy / Intune settings for folders, file types, exclusions and limits. Silent install, no admin rights at runtime.
- **Respects boundaries.** Exclude HR, legal-hold or any sensitive folders; skips cloud-only OneDrive files.

**How it compares**
| | AutoSave | File History | Cloud backup | **DraftVault** |
|---|---|---|---|---|
| Local Desktop files | No | Hourly, if enabled | Yes | **Every change** |
| Edits you never saved | No | No | No | **Yes** |
| Data stays on device | No | Needs a 2nd drive | No | **Yes** |
| Setup | Move files to cloud | Per-PC, external drive | Agent + cloud | **One agent** |

**Pricing (pilot)**
- Team: $3 per user per month, 25-seat minimum.
- Enterprise: $5 per user per month, adds central policy templates, audit logging and priority support.
- **Free 30-day pilot on 25 machines.** We measure "lost file" tickets before and after.

**Built for** firms where people live in Excel and Word on local machines: construction, engineering, accounting, legal, insurance, healthcare admin.
