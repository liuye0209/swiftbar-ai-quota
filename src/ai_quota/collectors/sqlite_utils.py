"""WAL-safe read-only SQLite connection helper using Python stdlib only."""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import tempfile
import urllib.parse
from typing import Iterator, Optional


@contextlib.contextmanager
def open_sqlite_readonly(db_path: str, timeout: float = 1.5) -> Iterator[sqlite3.Connection]:
    """
    Open a SQLite database read-only, including WAL-mode DBs whose -shm is absent.

    1. Try standard URI ``?mode=ro`` and run a lightweight schema probe.
    2. On OperationalError:
       - If no non-empty ``-wal`` sidecar exists (cleanly-closed WAL DB),
         reopen with ``?mode=ro&immutable=1`` (zero filesystem writes).
       - If a non-empty ``-wal`` sidecar exists, copy the DB + sidecars into
         a private 0700 temporary directory so WAL frames are safely visible
         without mutating the original directory.
    """
    encoded = urllib.parse.quote(db_path, safe="/")
    conn: Optional[sqlite3.Connection] = None
    tmp_dir: Optional[tempfile.TemporaryDirectory] = None
    try:
        try:
            conn = sqlite3.connect(f"file:{encoded}?mode=ro", uri=True, timeout=timeout)
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        except sqlite3.OperationalError:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None

            wal_path = f"{db_path}-wal"
            has_wal_data = False
            try:
                has_wal_data = os.path.isfile(wal_path) and os.path.getsize(wal_path) > 0
            except OSError:
                has_wal_data = False

            if not has_wal_data:
                conn = sqlite3.connect(
                    f"file:{encoded}?mode=ro&immutable=1",
                    uri=True,
                    timeout=timeout,
                )
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
            else:
                tmp_dir = tempfile.TemporaryDirectory(prefix="aiq_sqlite_")
                try:
                    os.chmod(tmp_dir.name, 0o700)
                except OSError:
                    pass
                dst = os.path.join(tmp_dir.name, "snapshot.sqlite")
                shutil.copy2(db_path, dst)
                try:
                    os.chmod(dst, 0o600)
                except OSError:
                    pass
                for suf in ("-wal", "-shm"):
                    side = db_path + suf
                    if os.path.isfile(side):
                        try:
                            shutil.copy2(side, dst + suf)
                            os.chmod(dst + suf, 0o600)
                        except OSError:
                            pass
                conn = sqlite3.connect(dst, timeout=timeout)
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
        yield conn
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        if tmp_dir is not None:
            try:
                tmp_dir.cleanup()
            except OSError:
                pass
