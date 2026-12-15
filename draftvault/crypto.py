"""Blob encryption. AES-256-GCM, data key wrapped by DPAPI on Windows."""
from __future__ import annotations

import hashlib
import hmac
import io
import logging
import os
import zlib
from pathlib import Path
from typing import BinaryIO, Protocol

from . import platform_win

log = logging.getLogger(__name__)

MAGIC_ENC = b"DV1E"
MAGIC_PLAIN = b"DV1P"
CHUNK = 1024 * 1024  # streaming block size: bounds memory use regardless of file size
_TAG = 16


class KeyProtector(Protocol):
    def protect(self, key: bytes) -> bytes: ...
    def unprotect(self, blob: bytes) -> bytes: ...


class DpapiProtector:
    """Binds the data key to this Windows user on this machine."""

    def protect(self, key: bytes) -> bytes:
        return platform_win.dpapi_protect(key)

    def unprotect(self, blob: bytes) -> bytes:
        return platform_win.dpapi_unprotect(blob)


class DevFileProtector:
    """Non-Windows development only: stores the key as-is with 0600 permissions."""

    def protect(self, key: bytes) -> bytes:
        return key

    def unprotect(self, blob: bytes) -> bytes:
        return blob


def default_protector() -> KeyProtector:
    if platform_win.IS_WINDOWS:
        return DpapiProtector()
    log.warning("DPAPI unavailable; using development key storage (not for production)")
    return DevFileProtector()


def load_or_create_key(vault_dir: str | os.PathLike, protector: KeyProtector) -> bytes:
    path = Path(vault_dir) / "key.bin"
    if path.exists():
        return protector.unprotect(path.read_bytes())
    key = os.urandom(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(protector.protect(key))
    os.replace(tmp, path)
    return key


class Codec:
    """Compress then (optionally) encrypt. Also defines the content digest used for dedup.

    Blob layout: MAGIC_PLAIN + zlib stream, or MAGIC_ENC + 12-byte nonce + AES-GCM
    ciphertext of the zlib stream + 16-byte tag (AAD = MAGIC_ENC). The streaming and
    one-shot methods read and write the same format.
    """

    def __init__(self, key: bytes | None):
        self._key = key

    @property
    def encrypted(self) -> bool:
        return self._key is not None

    def hasher(self):
        # Keyed digest when encrypted so blob names don't reveal well-known file hashes.
        if self._key is not None:
            return hmac.new(self._key, digestmod=hashlib.sha256)
        return hashlib.sha256()

    def digest(self, data: bytes) -> str:
        h = self.hasher()
        h.update(data)
        return h.hexdigest()

    def digest_stream(self, src: BinaryIO) -> tuple[str, int]:
        """Hash a stream in fixed-size blocks. Returns (digest, size)."""
        h, size = self.hasher(), 0
        while chunk := src.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
        return h.hexdigest(), size

    def _cipher(self, nonce: bytes, tag: bytes | None = None):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        return Cipher(algorithms.AES(self._key), modes.GCM(nonce, tag))

    def encode_stream(self, src: BinaryIO, dst: BinaryIO) -> tuple[str, int, int]:
        """Compress (and encrypt) src into dst block by block, hashing the plaintext as it
        goes. Returns (digest, plaintext size, stored size)."""
        h, size = self.hasher(), 0
        comp = zlib.compressobj(6)
        if self._key is None:
            header, enc = MAGIC_PLAIN, None
        else:
            nonce = os.urandom(12)
            enc = self._cipher(nonce).encryptor()
            enc.authenticate_additional_data(MAGIC_ENC)
            header = MAGIC_ENC + nonce
        dst.write(header)
        stored = len(header)

        def emit(packed: bytes) -> None:
            nonlocal stored
            out = enc.update(packed) if enc else packed
            dst.write(out)
            stored += len(out)

        while chunk := src.read(CHUNK):
            h.update(chunk)
            size += len(chunk)
            emit(comp.compress(chunk))
        emit(comp.flush())
        if enc:
            tail = enc.finalize() + enc.tag
            dst.write(tail)
            stored += len(tail)
        return h.hexdigest(), size, stored

    def decode_stream(self, src: BinaryIO, dst: BinaryIO) -> int:
        """Inverse of encode_stream. src must be seekable when encrypted (the tag sits at the
        end). Plaintext reaches dst before the tag is checked, so write dst to a temp file and
        only keep it if this returns without raising. Returns plaintext size."""
        magic = src.read(4)
        if magic == MAGIC_PLAIN:
            dec, remaining = None, None
        elif magic == MAGIC_ENC:
            if self._key is None:
                raise ValueError("Blob is encrypted but no key is loaded")
            nonce = src.read(12)
            end = src.seek(0, os.SEEK_END)
            src.seek(end - _TAG)
            tag = src.read(_TAG)
            src.seek(16)
            remaining = end - _TAG - 16
            if remaining < 0:
                raise ValueError("Truncated blob")
            dec = self._cipher(nonce, tag).decryptor()
            dec.authenticate_additional_data(MAGIC_ENC)
        else:
            raise ValueError("Unknown blob format")
        dz = zlib.decompressobj()
        written = 0

        def inflate(packed: bytes) -> None:
            nonlocal written
            # max_length keeps a highly compressible block from expanding all at once.
            buf = packed
            while buf:
                try:
                    out = dz.decompress(buf, CHUNK)
                except zlib.error as exc:  # garbage from a wrong key or a damaged blob
                    raise ValueError("Blob failed authentication or is corrupted") from exc
                dst.write(out)
                written += len(out)
                buf = dz.unconsumed_tail

        while True:
            n = CHUNK if remaining is None else min(CHUNK, remaining)
            if n == 0:
                break
            block = src.read(n)
            if not block:
                break
            if remaining is not None:
                remaining -= len(block)
            inflate(dec.update(block) if dec else block)
        if dec:
            from cryptography.exceptions import InvalidTag
            try:
                inflate(dec.finalize())
            except InvalidTag as exc:
                raise ValueError("Blob failed authentication (wrong key or corrupted)") from exc
        out = dz.flush()
        dst.write(out)
        written += len(out)
        if not dz.eof:
            raise ValueError("Truncated blob")
        return written

    def encode(self, data: bytes) -> bytes:
        out = io.BytesIO()
        self.encode_stream(io.BytesIO(data), out)
        return out.getvalue()

    def decode(self, blob: bytes) -> bytes:
        out = io.BytesIO()
        self.decode_stream(io.BytesIO(blob), out)
        return out.getvalue()
