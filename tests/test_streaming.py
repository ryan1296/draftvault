"""Streaming codec and store: bounded memory, same blob format, integrity checks."""
import io
import os
import zlib

import pytest

from draftvault import crypto
from draftvault.crypto import MAGIC_ENC, Codec
from draftvault.store import FileReadError


def _legacy_encode(key: bytes, data: bytes) -> bytes:
    """The pre-streaming one-shot format, to prove existing vaults still read."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return MAGIC_ENC + nonce + AESGCM(key).encrypt(nonce, zlib.compress(data, 6), MAGIC_ENC)


@pytest.mark.parametrize("key", [None, b"k" * 32])
def test_multi_chunk_roundtrip(key, monkeypatch):
    monkeypatch.setattr(crypto, "CHUNK", 1000)  # force many blocks
    data = os.urandom(5000) + b"A" * 50_000 + os.urandom(1234)
    c = Codec(key)
    out = io.BytesIO()
    digest, size, stored = c.encode_stream(io.BytesIO(data), out)
    assert digest == c.digest(data) and size == len(data) and stored == len(out.getvalue())
    assert c.decode(out.getvalue()) == data


def test_reads_blobs_written_by_previous_format():
    key = b"k" * 32
    data = b"old vault contents " * 1000
    assert Codec(key).decode(_legacy_encode(key, data)) == data


def test_new_blobs_readable_by_previous_decoder():
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = b"k" * 32
    blob = Codec(key).encode(b"forward compatible")
    nonce, ct = blob[4:16], blob[16:]
    assert zlib.decompress(AESGCM(key).decrypt(nonce, ct, MAGIC_ENC)) == b"forward compatible"


def test_tampered_blob_rejected():
    c = Codec(b"k" * 32)
    blob = bytearray(c.encode(b"secret" * 100))
    blob[20] ^= 1
    with pytest.raises(ValueError):
        c.decode(bytes(blob))


def test_wrong_key_rejected():
    blob = Codec(b"k" * 32).encode(b"secret")
    with pytest.raises(ValueError):
        Codec(b"j" * 32).decode(blob)


def test_truncated_blob_rejected():
    c = Codec(None)
    with pytest.raises(ValueError):
        c.decode(c.encode(os.urandom(5000))[:-10])


def test_add_file_and_restore_large(vault, tmp_path, monkeypatch):
    monkeypatch.setattr(crypto, "CHUNK", 4096)
    f = tmp_path / "big.xlsx"
    data = os.urandom(300_000)
    f.write_bytes(data)
    v = vault.add_file(str(f))
    assert v.size == len(data)
    dest = vault.restore(v.id, dest=tmp_path / "out.xlsx")
    assert dest.read_bytes() == data
    assert not list(tmp_path.glob("*.dvtmp"))


def test_file_changing_between_passes_is_rejected_and_leaves_no_blob(vault, tmp_path, monkeypatch):
    f = tmp_path / "a.docx"
    f.write_bytes(b"first")
    real = vault.codec.encode_stream

    def racing(src, dst):
        src.read()  # simulate the file being rewritten between hash pass and store pass
        return real(io.BytesIO(b"rewritten"), dst)

    monkeypatch.setattr(vault.codec, "encode_stream", racing)
    with pytest.raises(FileReadError):
        vault.add_file(str(f), retries=1)
    assert vault.stats()["versions"] == 0
    assert not [p for p in vault.objects.rglob("*") if p.is_file()]


def test_unchanged_content_skips_compression(vault, monkeypatch):
    vault.add_bytes("/a.docx", b"same", now=1)
    monkeypatch.setattr(vault.codec, "encode_stream", lambda *a: pytest.fail("re-encoded"))
    assert vault.add_bytes("/a.docx", b"same", now=2) is None
