import os
from pathlib import Path

from draftvault.scanner import Scanner, is_temp_or_lock


def _touch(p: Path, data: bytes, mtime: float | None = None):
    p.write_bytes(data)
    if mtime is not None:
        os.utime(p, (mtime, mtime))


def test_temp_and_lock_names():
    for n in ["~$Budget.xlsx", "~WRL0001.tmp", "8F3A.tmp", ".~lock.a.docx#", "file.crdownload"]:
        assert is_temp_or_lock(n), n
    for n in ["Budget.xlsx", "report~final.docx", "a.pdf"]:
        assert not is_temp_or_lock(n), n


def test_captures_new_and_changed_files_only(cfg, vault, clock):
    desk = Path(cfg.watch_dirs[0])
    _touch(desk / "Budget.xlsx", b"v1", 1000)
    _touch(desk / "notes.exe", b"nope", 1000)
    _touch(desk / "~$Budget.xlsx", b"lock", 1000)
    s = Scanner(cfg, vault, clock=clock)
    assert [Path(v.path).name for v in s.scan_once()] == ["Budget.xlsx"]
    assert s.scan_once() == []
    _touch(desk / "Budget.xlsx", b"v2", 2000)
    assert len(s.scan_once()) == 1
    assert len(vault.versions_for(str(desk / "Budget.xlsx"))) == 2


def test_settle_delay(cfg, vault, clock):
    cfg.settle_seconds = 5
    desk = Path(cfg.watch_dirs[0])
    _touch(desk / "Memo.docx", b"v1", 1000)
    s = Scanner(cfg, vault, clock=clock)
    assert s.scan_once() == []          # first seen, waiting to settle
    clock.advance(2)
    assert s.scan_once() == []
    clock.advance(4)
    assert len(s.scan_once()) == 1


def test_subdirs_and_excludes(cfg, vault, clock):
    desk = Path(cfg.watch_dirs[0])
    (desk / "Projects" / "BBX").mkdir(parents=True)
    (desk / "node_modules").mkdir()
    (desk / "Private").mkdir()
    _touch(desk / "Projects" / "BBX" / "RFI log.xlsx", b"r")
    _touch(desk / "node_modules" / "x.pdf", b"n")
    _touch(desk / "Private" / "hr.docx", b"p")
    cfg.exclude_globs = ["*private*"]
    s = Scanner(cfg, vault, clock=clock)
    assert [Path(v.path).name for v in s.scan_once()] == ["RFI log.xlsx"]


def test_vault_inside_watch_dir_is_skipped(tmp_path, clock):
    from draftvault.config import Config
    from draftvault.crypto import Codec
    from draftvault.store import Vault
    desk = tmp_path / "Desktop"
    desk.mkdir()
    v = Vault(desk / "vaultdir", Codec(None))
    (desk / "vaultdir" / "fake.pdf").write_bytes(b"x")
    _touch(desk / "a.pdf", b"a")
    cfg = Config(watch_dirs=[str(desk)], vault_dir=str(desk / "vaultdir"), settle_seconds=0)
    assert [Path(x.path).name for x in Scanner(cfg, v, clock=clock).scan_once()] == ["a.pdf"]
    v.close()


def test_restart_does_not_recapture(cfg, vault, clock):
    desk = Path(cfg.watch_dirs[0])
    _touch(desk / "a.pdf", b"a", 1000)
    assert len(Scanner(cfg, vault, clock=clock).scan_once()) == 1
    s2 = Scanner(cfg, vault, clock=clock)
    assert s2.scan_once() == []
    assert vault.stats()["versions"] == 1


def test_oversize_file_skipped(cfg, vault, clock):
    cfg.max_file_bytes = 10
    desk = Path(cfg.watch_dirs[0])
    _touch(desk / "huge.pdf", b"x" * 100)
    assert Scanner(cfg, vault, clock=clock).scan_once() == []
