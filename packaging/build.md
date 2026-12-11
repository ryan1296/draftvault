# Building the Windows demo

On a Windows 10/11 machine with Python 3.11+:

```powershell
py -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install .[windows] pyinstaller
pyinstaller --onefile --noconsole --name draftvault --collect-submodules win32com draftvault\__main__.py
# CLI build for support use:
pyinstaller --onefile --name draftvault-cli draftvault\__main__.py
copy packaging\install-task.ps1 dist\
cd dist; powershell -ExecutionPolicy Bypass -File .\install-task.ps1
```

Then follow the test plan in `docs/OFFICE_ADDIN.md`.

Productionization (not done): code-signing cert, WiX/MSI wrapper that runs the task registration per user at first logon, ADMX template mirroring `policy-example.reg`, Intune Win32 package (`IntuneWinAppUtil`).

## MSI (WiX v4)
```powershell
dotnet tool install --global wix
wix build packaging\wix\DraftVault.wxs -d BinDir=dist -o dist\DraftVault.msi
msiexec /i dist\DraftVault.msi /qn   # silent per-user install, no admin
```

## Group Policy
Copy `packaging\admx\DraftVault.admx` and `packaging\admx\en-US\DraftVault.adml` into `C:\Windows\PolicyDefinitions` (or the domain Central Store). Settings appear under Administrative Templates > DraftVault for both Computer and User. Machine policy wins over user policy, which wins over the JSON config.
