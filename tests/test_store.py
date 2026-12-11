import os

import pytest

from draftvault.crypto import Codec, DevFileProtector, load_or_create_key
from draftvault.store import Vault


def test_dedup_same_content_same_path(vault):
    a = vault.add_bytes("/x/a.xlsx", b"hello", now=1)
    b = vault.add_bytes("/x/a.xlsx", b"hello", now=2)
    assert a is not None and b is None
    assert vault.stats()["versions"] == 1


def test_dedup_blob_shared_across_paths(vault):
    vault.add_bytes("/x/a.docx", b"same", now=1)
    vault.add_bytes("/y/b.docx", b"same", now=2)
    s = vault.stats()
    assert s["versions"] == 2 and s["blobs"] == 1


def test_versions_and_roundtrip(vault):
    for i in range(3):
        vault.add_bytes("/x/r.pptx", f"v{i}".encode() * 100, now=i)
    vers = vault.versions_for("/x/r.pptx")
    assert [vault.read_version(v.id) for v in vers] == [f"v{i}".encode() * 100 for i in (2, 1, 0)]


def test_blobs_are_encrypted_on_disk(vault):
    secret = b"Q4 revenue forecast CONFIDENTIAL" * 10
    v = vault.add_bytes("/x/s.docx", secret, now=1)
    raw = (vault.objects / v.hash[:2] / v.hash).read_bytes()
    assert secret[:20] not in raw and raw.startswith(b"DV1E")


def test_wrong_key_cannot_read(tmp_path):
    v1 = Vault(tmp_path / "v", Codec(b"a" * 32))
    ver = v1.add_bytes("/x/a.pdf", b"data", now=1)
    v1.close()
    v2 = Vault(tmp_path / "v", Codec(b"b" * 32))
    with pytest.raises(Exception):
        v2.read_version(ver.id)
    v2.close()


def test_unencrypted_mode(tmp_path):
    v = Vault(tmp_path / "v", Codec(None))
    ver = v.add_bytes("/x/a.csv", b"a,b\n1,2\n", now=1)
    assert v.read_version(ver.id) == b"a,b\n1,2\n"
    assert not v.stats()["encrypted"]
    v.close()


def test_key_file_persists(tmp_path):
    k1 = load_or_create_key(tmp_path, DevFileProtector())
    k2 = load_or_create_key(tmp_path, DevFileProtector())
    assert k1 == k2 and len(k1) == 32


def test_restore_never_clobbers_by_default(vault, tmp_path):
    original = tmp_path / "Budget.xlsx"
    original.write_bytes(b"v1")
    v1 = vault.add_file(str(original))
    original.write_bytes(b"v2-current")
    dest = vault.restore(v1.id)
    assert dest.parent == tmp_path and dest.name.startswith("Budget (DraftVault ")
    assert dest.read_bytes() == b"v1"
    assert original.read_bytes() == b"v2-current"
    with pytest.raises(FileExistsError):
        vault.restore(v1.id, dest=original)
    vault.restore(v1.id, dest=original, overwrite=True)
    assert original.read_bytes() == b"v1"


def test_restore_unsaved_goes_to_recovered_dir(vault, tmp_path):
    v = vault.add_bytes(os.path.join("<unsaved>", "Excel", "Book1.xlsx"), b"x", source="com_snapshot",
                        app="Excel", note="Book1", now=1)
    dest = vault.restore(v.id, recovered_dir=tmp_path / "rec")
    assert dest.parent == tmp_path / "rec" and dest.name.startswith("Book1 (DraftVault ")


def test_add_file_missing_returns_none(vault, tmp_path):
    assert vault.add_file(str(tmp_path / "nope.docx")) is None


def test_search_and_list(vault):
    vault.add_bytes("/a/Budget.xlsx", b"1", now=1)
    vault.add_bytes("/a/Budget.xlsx", b"2", now=2)
    vault.add_bytes("/a/Memo.docx", b"3", now=3)
    files = vault.list_files("budget")
    assert len(files) == 1 and files[0].versions == 2
    assert len(vault.list_files()) == 2
