"""Content-addressed, deduplicated version store with a SQLite index."""
from __future__ import annotations

import io
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Callable, Iterable

from .crypto import Codec

SCHEMA = """
CREATE TABLE IF NOT EXISTS blobs (
    hash        TEXT PRIMARY KEY,
    size        INTEGER NOT NULL,
    stored_size INTEGER NOT NULL,
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT NOT NULL,
    path_key    TEXT NOT NULL,
    hash        TEXT NOT NULL REFERENCES blobs(hash),
    size        INTEGER NOT NULL,
    mtime       REAL,
    captured_at REAL NOT NULL,
    source      TEXT NOT NULL,
    app         TEXT,
    note        TEXT
);
CREATE INDEX IF NOT EXISTS ix_versions_path ON versions(path_key, captured_at);
CREATE INDEX IF NOT EXISTS ix_versions_time ON versions(captured_at);
CREATE INDEX IF NOT EXISTS ix_versions_hash ON versions(hash);
"""

SOURCES = ("watch", "autorecover", "com_snapshot")


def path_key(path: str) -> str:
    """Case-insensitive on Windows, exact elsewhere."""
    return os.path.normcase(os.path.abspath(path))


@dataclass(frozen=True)
class Version:
    id: int
    path: str
    hash: str
    size: int
    mtime: float | None
    captured_at: float
    source: str
    app: str | None
    note: str | None

    @property
    def captured_local(self) -> str:
        return datetime.fromtimestamp(self.captured_at).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class FileSummary:
    path: str
    versions: int
    latest_at: float
    total_size: int


class FileReadError(OSError):
    """File could not be read (locked by another process, vanished, permission)."""


class Vault:
    def __init__(self, root: str | os.PathLike, codec: Codec):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.objects.mkdir(parents=True, exist_ok=True)
        self.codec = codec
        self.db = sqlite3.connect(self.root / "index.sqlite3", isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ---- writing --------------------------------------------------------------

    def _blob_path(self, digest: str) -> Path:
        return self.objects / digest[:2] / digest

    def _has_blob(self, digest: str) -> bool:
        row = self.db.execute("SELECT 1 FROM blobs WHERE hash=?", (digest,)).fetchone()
        return bool(row) and self._blob_path(digest).exists()

    def _put_blob(self, digest: str, src: BinaryIO, now: float) -> None:
        """Stream src into the blob for digest. Raises FileReadError if src no longer hashes
        to digest (the file changed between the hash pass and this one)."""
        if self._has_blob(digest):
            return
        target = self._blob_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        try:
            with open(tmp, "wb") as fh:
                got, size, stored = self.codec.encode_stream(src, fh)
                if got != digest:
                    raise FileReadError("content changed while storing")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        self.db.execute(
            "INSERT OR REPLACE INTO blobs(hash,size,stored_size,created_at) VALUES (?,?,?,?)",
            (digest, size, stored, now),
        )

    def _add_stream(
        self,
        path: str,
        src: BinaryIO,
        *,
        mtime: float | None,
        source: str,
        app: str | None,
        note: str | None,
        now: float | None,
        verify: Callable[[], None] | None = None,
    ) -> Version | None:
        """Two streaming passes over a seekable source: hash it (cheap, skips unchanged
        content), then compress/encrypt only if the blob is new. Memory stays at a few
        CHUNKs whatever the file size."""
        if source not in SOURCES:
            raise ValueError(f"Unknown source {source!r}")
        now = time.time() if now is None else now
        digest, size = self.codec.digest_stream(src)
        latest = self.latest_for(path, source=source)
        if latest and latest.hash == digest:
            if mtime is not None and latest.mtime != mtime:
                self.db.execute("UPDATE versions SET mtime=? WHERE id=?", (mtime, latest.id))
            return None
        fresh = not self._has_blob(digest)
        self.db.execute("BEGIN")
        try:
            src.seek(0)
            self._put_blob(digest, src, now)
            cur = self.db.execute(
                "INSERT INTO versions(path,path_key,hash,size,mtime,captured_at,source,app,note)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (path, path_key(path), digest, size, mtime, now, source, app, note),
            )
            if verify:
                verify()  # last chance to reject (e.g. the file changed under us)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            if fresh:  # don't leave a blob file the index no longer knows about
                self._blob_path(digest).unlink(missing_ok=True)
            raise
        return self.get(cur.lastrowid)

    def add_bytes(
        self,
        path: str,
        data: bytes,
        *,
        mtime: float | None = None,
        source: str = "watch",
        app: str | None = None,
        note: str | None = None,
        now: float | None = None,
    ) -> Version | None:
        """Store a version. Returns None when identical to the latest version from this source."""
        # BytesIO over bytes shares the buffer, so this adds no copy of data.
        return self._add_stream(path, io.BytesIO(data), mtime=mtime, source=source, app=app,
                                note=note, now=now)

    def add_file(
        self,
        path: str,
        *,
        source: str = "watch",
        app: str | None = None,
        note: str | None = None,
        now: float | None = None,
        retries: int = 3,
        retry_delay: float = 0.5,
    ) -> Version | None:
        """Read a file (retrying on sharing violations) and store it."""
        last_err: OSError | None = None
        for attempt in range(retries):
            try:
                st = os.stat(path)

                def unchanged() -> None:  # guard against the file changing mid-read
                    if os.stat(path).st_mtime_ns != st.st_mtime_ns:
                        raise FileReadError(f"{path} changed while reading")

                with open(path, "rb") as fh:
                    return self._add_stream(path, fh, mtime=st.st_mtime, source=source, app=app,
                                            note=note, now=now, verify=unchanged)
            except FileNotFoundError:
                return None
            except OSError as exc:  # PermissionError = sharing violation on Windows
                last_err = exc
                if attempt + 1 < retries:
                    time.sleep(retry_delay)
        raise FileReadError(str(last_err)) from last_err

    # ---- reading --------------------------------------------------------------

    _COLS = "id,path,hash,size,mtime,captured_at,source,app,note"

    def _rows(self, sql: str, args: Iterable = ()) -> list[Version]:
        return [Version(*r) for r in self.db.execute(sql, tuple(args))]

    def get(self, version_id: int) -> Version | None:
        rows = self._rows(f"SELECT {self._COLS} FROM versions WHERE id=?", (version_id,))
        return rows[0] if rows else None

    def latest_for(self, path: str, source: str | None = None) -> Version | None:
        sql = f"SELECT {self._COLS} FROM versions WHERE path_key=?"
        args: list = [path_key(path)]
        if source:
            sql += " AND source=?"
            args.append(source)
        rows = self._rows(sql + " ORDER BY captured_at DESC, id DESC LIMIT 1", args)
        return rows[0] if rows else None

    def versions_for(self, path: str) -> list[Version]:
        return self._rows(
            f"SELECT {self._COLS} FROM versions WHERE path_key=? ORDER BY captured_at DESC, id DESC",
            (path_key(path),),
        )

    def search_versions(self, text: str, limit: int = 200) -> list[Version]:
        return self._rows(
            f"SELECT {self._COLS} FROM versions WHERE path LIKE ? OR note LIKE ?"
            " ORDER BY captured_at DESC, id DESC LIMIT ?",
            (f"%{text}%", f"%{text}%", limit),
        )

    def list_files(self, text: str | None = None) -> list[FileSummary]:
        sql = ("SELECT MAX(path), COUNT(*), MAX(captured_at), SUM(size) FROM versions"
               + (" WHERE path LIKE ? OR note LIKE ?" if text else "")
               + " GROUP BY path_key ORDER BY MAX(captured_at) DESC")
        args = (f"%{text}%", f"%{text}%") if text else ()
        return [FileSummary(*r) for r in self.db.execute(sql, args)]

    def latest_watch_signatures(self) -> dict[str, tuple[int, float | None]]:
        """path_key -> (size, mtime) of the newest watcher capture, used to seed the scanner."""
        out: dict[str, tuple[int, float | None]] = {}
        for pk, size, mtime in self.db.execute(
            "SELECT v.path_key, v.size, v.mtime FROM versions v JOIN ("
            "  SELECT path_key, MAX(id) AS mid FROM versions WHERE source='watch' GROUP BY path_key"
            ") m ON v.id = m.mid"
        ):
            out[pk] = (size, mtime)
        return out

    def read_version(self, version_id: int) -> bytes:
        v = self.get(version_id)
        if v is None:
            raise KeyError(f"No version {version_id}")
        with open(self._blob_path(v.hash), "rb") as fh:
            out = io.BytesIO()
            self.codec.decode_stream(fh, out)
            return out.getvalue()

    def restore(self, version_id: int, dest: str | os.PathLike | None = None,
                overwrite: bool = False, recovered_dir: str | os.PathLike | None = None) -> Path:
        """Write a version back to disk. Never overwrites unless asked."""
        v = self.get(version_id)
        if v is None:
            raise KeyError(f"No version {version_id}")
        if dest is None:
            stamp = datetime.fromtimestamp(v.captured_at).strftime("%Y-%m-%d %H%M%S")
            src = Path(v.path)
            stem = (v.note or src.stem) if v.source != "watch" else src.stem
            name = f"{stem} (DraftVault {stamp}){src.suffix}"
            if v.source == "watch" and src.parent.exists():
                folder = src.parent
            else:
                folder = Path(recovered_dir) if recovered_dir else Path.home() / "Desktop" / "DraftVault Recovered"
            dest = folder / name
        dest = Path(dest)
        if dest.exists() and not overwrite:
            raise FileExistsError(f"{dest} exists; pass overwrite=True to replace it")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".dvtmp")
        try:
            with open(self._blob_path(v.hash), "rb") as src, open(tmp, "wb") as out:
                self.codec.decode_stream(src, out)
            os.replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return dest

    # ---- deletion / accounting -----------------------------------------------

    def delete_versions(self, ids: Iterable[int]) -> int:
        ids = list(ids)
        if not ids:
            return 0
        self.db.execute("BEGIN")
        try:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                self.db.execute(f"DELETE FROM versions WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return len(ids)

    def gc_blobs(self) -> int:
        """Delete blobs no version references. Returns stored bytes freed."""
        orphans = self.db.execute(
            "SELECT hash, stored_size FROM blobs WHERE hash NOT IN (SELECT DISTINCT hash FROM versions)"
        ).fetchall()
        freed = 0
        for digest, stored in orphans:
            try:
                self._blob_path(digest).unlink()
            except FileNotFoundError:
                pass
            freed += stored
            self.db.execute("DELETE FROM blobs WHERE hash=?", (digest,))
        return freed

    def total_stored_bytes(self) -> int:
        return self.db.execute("SELECT COALESCE(SUM(stored_size),0) FROM blobs").fetchone()[0]

    def stats(self) -> dict:
        v, files, logical = self.db.execute(
            "SELECT COUNT(*), COUNT(DISTINCT path_key), COALESCE(SUM(size),0) FROM versions").fetchone()
        blobs = self.db.execute("SELECT COUNT(*) FROM blobs").fetchone()[0]
        by_source = dict(self.db.execute("SELECT source, COUNT(*) FROM versions GROUP BY source"))
        oldest = self.db.execute("SELECT MIN(captured_at) FROM versions").fetchone()[0]
        return {
            "versions": v,
            "files": files,
            "blobs": blobs,
            "logical_bytes": logical,
            "stored_bytes": self.total_stored_bytes(),
            "by_source": by_source,
            "oldest_capture": oldest,
            "encrypted": self.codec.encrypted,
        }
