"""Common project ledger connection. A report query never creates or migrates a file."""
from contextlib import contextmanager
import sqlite3

VERSION = 2


@contextmanager
def connection(path, write):
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    uri = path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
    db = sqlite3.connect(uri, uri=True, timeout=20)
    try:
        db.execute("pragma trusted_schema=OFF")
        version = db.execute("pragma user_version").fetchone()[0]
        if version > VERSION:
            raise ValueError(f"Unsupported experiment database version {version}")
        if write and version < VERSION:
            # Domain tables grow independently. Never fabricate missing observations.
            db.execute(f"pragma user_version={VERSION}")
        if not write:
            db.execute("pragma query_only=ON")
        yield db
    finally:
        db.close()
