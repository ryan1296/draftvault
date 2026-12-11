import json
from pathlib import Path

import pytest

from draftvault import cli
from draftvault.config import Config, apply_overrides, load_config, parse_size


def test_parse_size():
    assert parse_size("5GB") == 5 * 1024**3
    assert parse_size("500 MB") == 500 * 1024**2
    assert parse_size("1.5g") == int(1.5 * 1024**3)
    assert parse_size(1234) == 1234
    with pytest.raises(ValueError):
        parse_size("lots")


def test_policy_beats_file(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"max_age_days": 30, "max_total_bytes": "2GB"}))
    cfg = load_config(f, policy_reader=lambda: {"max_age_days": "7", "watch_dirs": r"C:\a;C:\b"})
    assert cfg.max_age_days == 7.0
    assert cfg.max_total_bytes == 2 * 1024**3
    assert cfg.watch_dirs == [r"C:\a", r"C:\b"]


def test_env_vars_expanded(monkeypatch):
    monkeypatch.setenv("DV_TEST_HOME", "/srv/u")
    cfg = load_config(None, policy_reader=lambda: {"watch_dirs": "$DV_TEST_HOME/Desktop",
                                                   "vault_dir": "${DV_TEST_HOME}/vault"})
    assert cfg.watch_dirs == ["/srv/u/Desktop"] and cfg.vault_dir == "/srv/u/vault"


def test_unknown_key_rejected():
    with pytest.raises(ValueError):
        apply_overrides(Config(), {"bogus": 1})


def test_cli_end_to_end(tmp_path, capsys):
    desk = tmp_path / "Desktop"
    desk.mkdir()
    (desk / "Bid Leveling.xlsx").write_bytes(b"v1")
    conf = tmp_path / "c.json"
    conf.write_text(json.dumps({"watch_dirs": [str(desk)], "vault_dir": str(tmp_path / "vault"),
                                "autorecover_enabled": False, "com_snapshot_enabled": False}))
    run = lambda *a: cli.main(["--config", str(conf), *a], policy_reader=dict)

    assert run("scan") == 0
    assert json.loads(capsys.readouterr().out)["scan"] == 1
    (desk / "Bid Leveling.xlsx").write_bytes(b"v2 changed")
    import os
    os.utime(desk / "Bid Leveling.xlsx", (2_000_000_000, 2_000_000_000))
    run("scan"); capsys.readouterr()

    assert run("list", "bid") == 0
    assert "Bid Leveling.xlsx" in capsys.readouterr().out
    assert run("versions", "Bid Leveling") == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    oldest_id = int(lines[-1].split()[0].lstrip("#"))
    assert run("restore", str(oldest_id)) == 0
    restored = Path(capsys.readouterr().out.strip().removeprefix("Restored to "))
    assert restored.read_bytes() == b"v1"
    assert run("stats") == 0
    assert json.loads(capsys.readouterr().out)["versions"] == 2
    assert run("prune") == 0
    assert run("restore", "99999") == 2
