from pathlib import Path

from draftvault.autorecover import AutoRecoverHarvester, default_sources, guess_document_name


def _env(tmp_path):
    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    (appdata / "Microsoft" / "Word").mkdir(parents=True)
    (appdata / "Microsoft" / "Excel" / "Budget((Autorecovered-309245312))").mkdir(parents=True)
    (appdata / "Microsoft" / "PowerPoint").mkdir(parents=True)
    (local / "Microsoft" / "Office" / "UnsavedFiles").mkdir(parents=True)
    return {"APPDATA": str(appdata), "LOCALAPPDATA": str(local)}, appdata, local


def test_name_guessing():
    assert guess_document_name(r"C:\x\Word\AutoRecovery save of Bid Leveling.asd") == "Bid Leveling"
    assert guess_document_name("/x/Excel/Budget((Autorecovered-309245312))/Budget.xlsb") == "Budget"
    assert guess_document_name("/x/UnsavedFiles/Document1_12345.asd") == "Document1"


def test_harvests_known_locations(tmp_path, vault, clock):
    env, appdata, local = _env(tmp_path)
    (appdata / "Microsoft" / "Word" / "AutoRecovery save of Memo.asd").write_bytes(b"w1")
    (appdata / "Microsoft" / "Excel" / "Budget((Autorecovered-309245312))" / "Budget.xlsb").write_bytes(b"x1")
    (appdata / "Microsoft" / "Word" / "Normal.dotm").write_bytes(b"template-ignored")
    (local / "Microsoft" / "Office" / "UnsavedFiles" / "Book1_99.xlsb").write_bytes(b"u1")
    h = AutoRecoverHarvester(vault, default_sources(env, registry=lambda *a: None), clock=clock)
    got = h.sweep()
    assert sorted((v.app, v.note) for v in got) == [("Excel", "Budget"), ("Office", "Book1"), ("Word", "Memo")]
    assert h.sweep() == []
    (appdata / "Microsoft" / "Word" / "AutoRecovery save of Memo.asd").write_bytes(b"w2-longer")
    assert [v.note for v in h.sweep()] == ["Memo"]


def test_registry_custom_path_added(tmp_path):
    env, *_ = _env(tmp_path)
    custom = tmp_path / "custom"
    srcs = default_sources(env, registry=lambda hive, key, val: str(custom) if "Excel" in key else None)
    assert any(s.folder == str(custom) and s.app == "Excel" for s in srcs)


def test_missing_env_yields_nothing():
    assert default_sources({}, registry=lambda *a: None) == []
