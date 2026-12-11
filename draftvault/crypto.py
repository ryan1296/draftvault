"""Blob encryption. AES-256-GCM, data key wrapped by DPAPI on Windows."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import zlib
from pathlib import Path
from typing import Protocol

from . import platform_win

log = logging.getLogger(__name__)

MAGIC_ENC = b"DV1E"
MAGIC_PLAIN = b"DV1P"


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
    """Compress then (optionally) encrypt. Also defines the content digest used for dedup."""

    def __init__(self, key: bytes | None):
        self._key = key
        if key is not None:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            self._aead = AESGCM(key)

    @property
    def encrypted(self) -> bool:
        return self._key is not None

    def digest(self, data: bytes) -> str:
        # Keyed digest when encrypted so blob names don't reveal well-known file hashes.
        if self._key is not None:
            return hmac.new(self._key, data, hashlib.sha256).hexdigest()
        return hashlib.sha256(data).hexdigest()

    def encode(self, data: bytes) -> bytes:
        packed = zlib.compress(data, 6)
        if self._key is None:
            return MAGIC_PLAIN + packed
        nonce = os.urandom(12)
        return MAGIC_ENC + nonce + self._aead.encrypt(nonce, packed, MAGIC_ENC)

    def decode(self, blob: bytes) -> bytes:
        magic, body = blob[:4], blob[4:]
        if magic == MAGIC_PLAIN:
            return zlib.decompress(body)
        if magic == MAGIC_ENC:
            if self._key is None:
                raise ValueError("Blob is encrypted but no key is loaded")
            nonce, ct = body[:12], body[12:]
            return zlib.decompress(self._aead.decrypt(nonce, ct, MAGIC_ENC))
        raise ValueError("Unknown blob format")
