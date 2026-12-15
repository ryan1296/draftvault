from draftvault import retention

DAY = 86400


def test_age_prune_keeps_latest(vault):
    now = 100 * DAY
    vault.add_bytes("/a.xlsx", b"old1", now=now - 30 * DAY)
    vault.add_bytes("/a.xlsx", b"old2", now=now - 20 * DAY)
    vault.add_bytes("/b.docx", b"only", now=now - 40 * DAY)
    vault.add_bytes("/a.xlsx", b"new", now=now - 1 * DAY)
    rep = retention.enforce(vault, max_age_days=14, max_total_bytes=10**9, keep_latest=True, now=now)
    assert rep.aged_out == 2
    assert [vault.read_version(v.id) for v in vault.versions_for("/a.xlsx")] == [b"new"]
    assert len(vault.versions_for("/b.docx")) == 1  # latest copy survives


def test_age_prune_without_keep_latest(vault):
    now = 100 * DAY
    vault.add_bytes("/b.docx", b"only", now=now - 40 * DAY)
    retention.enforce(vault, max_age_days=14, max_total_bytes=10**9, keep_latest=False, now=now)
    assert vault.stats()["versions"] == 0 and vault.stats()["blobs"] == 0
    assert not any(p.is_file() for p in vault.objects.rglob("*"))


def test_size_cap_evicts_oldest_non_latest_first(vault):
    import os
    blobs = [os.urandom(10_000) for _ in range(6)]  # incompressible
    for i, b in enumerate(blobs[:5]):
        vault.add_bytes("/big.xlsx", b, now=i)
    vault.add_bytes("/other.docx", blobs[5], now=0.5)  # old but the only (latest) copy
    total = vault.total_stored_bytes()
    cap = total - 25_000  # forces ~3 evictions
    rep = retention.enforce(vault, max_age_days=365, max_total_bytes=cap, keep_latest=True, now=10)
    assert vault.total_stored_bytes() <= cap
    assert rep.evicted_for_size == 3
    remaining = [vault.read_version(v.id) for v in vault.versions_for("/big.xlsx")]
    assert remaining == [blobs[4], blobs[3]]
    assert len(vault.versions_for("/other.docx")) == 1


def test_size_cap_shared_blob_only_counts_once(vault):
    vault.add_bytes("/a.docx", b"x" * 5000, now=1)
    vault.add_bytes("/b.docx", b"x" * 5000, now=2)  # same blob
    total = vault.total_stored_bytes()
    retention.enforce(vault, max_age_days=365, max_total_bytes=total, now=3)
    assert vault.stats()["versions"] == 2


def test_size_cap_never_deletes_newest_copy_of_file_on_disk(vault, tmp_path, caplog):
    """Reproduces the Dec 12 PC test bug: a cap below the size of current files used to
    delete their only backups, silently."""
    import logging
    import os
    a = tmp_path / "a.xlsx"
    b = tmp_path / "b.docx"
    a.write_bytes(os.urandom(20_000))
    b.write_bytes(os.urandom(20_000))
    vault.add_file(str(a), source="watch", now=1)
    vault.add_file(str(b), source="watch", now=2)
    cap = 10_000  # smaller than either file
    with caplog.at_level(logging.WARNING, logger="draftvault.retention"):
        rep = retention.enforce(vault, max_age_days=365, max_total_bytes=cap, now=3)
    assert len(vault.versions_for(str(a))) == 1
    assert len(vault.versions_for(str(b))) == 1
    assert rep.evicted_for_size == 0
    assert rep.protected_current == 2
    assert rep.cap_unmet and rep.over_cap_bytes == vault.total_stored_bytes() - cap
    assert "can't be met" in caplog.text


def test_size_cap_still_evicts_old_versions_and_deleted_files(vault, tmp_path):
    import os
    live = tmp_path / "live.xlsx"
    gone = tmp_path / "gone.docx"  # never created on disk: the user deleted it
    old_live = os.urandom(20_000)
    vault.add_bytes(str(live), old_live, now=1)
    vault.add_bytes(str(gone), os.urandom(20_000), now=2)
    live.write_bytes(os.urandom(20_000))
    vault.add_file(str(live), source="watch", now=3)
    rep = retention.enforce(vault, max_age_days=365, max_total_bytes=25_000, now=4)
    assert rep.evicted_for_size == 2
    assert [v.captured_at for v in vault.versions_for(str(live))] == [3]
    assert vault.versions_for(str(gone)) == []
    assert not rep.cap_unmet
