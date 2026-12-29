"""Local project state. The owner controls this directory and the running process."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath

PROJECT_ID = 0x51535031


def timestamp() -> int:
    """UTC milliseconds since the Unix epoch."""
    return time.time_ns() // 1_000_000


def encode(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )


def fingerprint(value: object) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def text(value: str, limit: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("Expected bounded nonempty text")
    if not value.isprintable() or value != value.strip():
        raise ValueError("Unexpected whitespace or control character")
    return value


def direct_path(path: str | Path) -> Path:
    """Validate the supplied path before resolving links or creating directories."""
    win = PureWindowsPath(path)
    if (
        str(path).replace(chr(92), "/").startswith("//")
        or win.drive.startswith(chr(92))
        or ":" in str(win)[len(win.drive) :]
        or (".." in win.parts)
        or (win.drive and not win.is_absolute())
    ):
        raise ValueError("Choose a local source")
    item = Path(path).absolute()
    if os.name == "nt":
        import ctypes

        # Local removable, fixed or RAM disk. Never query a UNC share.
        if ctypes.windll.kernel32.GetDriveTypeW(item.anchor) not in (2, 3, 6):
            raise ValueError("Local drive required")
    for part in (*reversed(item.parents), item):
        if part.is_symlink() or part.is_junction():
            raise ValueError("Choose a direct local path")
    return item


def check_folder(folder: Path) -> None:
    item = direct_path(folder)
    if item.exists() and not item.is_dir():
        raise ValueError("Workspace folder required")


def check_database(file: Path) -> None:
    check_folder(file.parent)
    for suffix in ("", "-journal", "-wal", "-shm"):
        item = Path(str(file) + suffix)
        if (
            item.is_symlink()
            or item.is_junction()
            or (item.exists() and (not item.is_file() or item.stat().st_nlink != 1))
        ):
            raise ValueError("Unsafe database path")


class Project:
    """One trusted local directory, short transactions and no persistent connection."""

    def __init__(self, root: str | Path, *, create: bool = False):
        if type(create) is not bool:
            raise TypeError("Use an explicit boolean creation flag")
        folder = direct_path(root)
        if create:
            folder.mkdir(exist_ok=True, parents=True)
        check_folder(folder)
        self.root = folder.resolve(strict=True)
        self.file = self.root / "project.sqlite"
        if not create and not self.file.is_file():
            raise FileNotFoundError("Initialize a workspace first")
        with self.db(write=True, initialize=create) as db:
            if create:
                db.execute("CREATE TABLE IF NOT EXISTS project (format INTEGER PRIMARY KEY)")
                db.execute("INSERT OR IGNORE INTO project VALUES(1)")
            if [row[0] for row in db.execute("SELECT format FROM project")] != [1]:
                raise ValueError("Unsupported workspace format")

    @contextmanager
    def db(self, *, write: bool = False, initialize: bool = False) -> Iterator[sqlite3.Connection]:
        if type(write) is not bool or type(initialize) is not bool:
            raise TypeError("Use explicit boolean database flags")
        check_database(self.file)
        mode = "rwc" if initialize else "rw"
        uri = f"{self.file.as_uri()}?mode={mode}"
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if not write:
                db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            app = db.execute("PRAGMA application_id").fetchone()[0]
            if initialize and not app and not db.execute("SELECT 1 FROM sqlite_schema").fetchone():
                db.execute(f"PRAGMA application_id={PROJECT_ID}")
            elif app != PROJECT_ID:
                raise ValueError("Unrecognized workspace database")
            yield db
            db.execute("COMMIT")

    def schema(self, *statements: str) -> None:
        """Install static module tables together. Never pass user-supplied statements."""
        with self.db(write=True) as db:
            for statement in statements:
                db.execute(statement)
