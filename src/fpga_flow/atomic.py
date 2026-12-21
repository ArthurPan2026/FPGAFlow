"""Same-directory atomic publication of formatted JSON records."""
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping


def write_json(path: Path, data: Mapping[str, Any], *, allow_nan: bool = False) -> None:
    """Caller owns parent creation, link checks and any higher-level locks."""
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=allow_nan)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
