"""Version directory paths as stored in the index: relative to the index directory when possible, so an
index built on Windows keeps working from WSL (and after the library folder moves with its index)."""

import sqlite3
from pathlib import Path, PurePosixPath, PureWindowsPath


def index_dir(conn: sqlite3.Connection) -> Path | None:
    """Directory holding the index database file; None for an in-memory index."""
    for _, name, file in conn.execute("PRAGMA database_list"):
        if name == "main" and file:
            return Path(file).resolve().parent
    return None


def to_stored_path(conn: sqlite3.Connection, version_dir) -> str:
    """POSIX path relative to the index directory, or the absolute path when the version lives elsewhere."""
    target = Path(version_dir).resolve()
    base = index_dir(conn)
    if base is not None and target.is_relative_to(base):
        return target.relative_to(base).as_posix()
    return str(target)


def from_stored_path(conn: sqlite3.Connection, stored: str) -> Path:
    """Version directory for a stored path. An absolute path that no longer holds a version (written by
    another OS or before the library moved) is matched by its longest suffix under the index directory."""
    base = index_dir(conn)
    windows = PureWindowsPath(stored)
    if not (windows.is_absolute() or PurePosixPath(stored).is_absolute()):
        return base / stored if base is not None else Path(stored)
    direct = Path(stored)
    if base is None or (direct / "manifest.json").is_file():
        return direct
    pure = windows if windows.drive or "\\" in stored else PurePosixPath(stored)
    parts = [part for part in pure.parts if part != pure.anchor]
    for start in range(len(parts) - 1):
        candidate = base.joinpath(*parts[start:])
        if (candidate / "manifest.json").is_file():
            return candidate
    return direct
