"""Deterministic single-compilation-unit projection for self-contained SV modules."""
from hashlib import sha256
from pathlib import Path
import re

from .fingerprint import _safe_relative, sha256_json

MAX_BYTES = 4 * 1024 * 1024


def project(root, paths):
    if not isinstance(paths,list) or not 2 <= len(paths) <= 32:
        raise ValueError("Expected 2..32 ordered module files")
    parts, members, seen = [], [], set()
    total = 0
    for path in paths:
        if (not isinstance(path,str) or Path(path).as_posix()!=path or
                Path(path).suffix not in (".v",".sv")):
            raise ValueError("Expected normalized project-relative Verilog paths")
        src = _safe_relative(root,path,must_exist=True)
        if not src.is_file() or src in seen or src.stat().st_size>MAX_BYTES:
            raise ValueError("Invalid or duplicate design member")
        seen.add(src)
        raw=src.read_bytes()
        total+=len(raw)+1
        if total>MAX_BYTES:
            raise ValueError("Compilation unit exceeds 4 MiB")
        text=raw.decode("utf8")
        if (not text.strip() or "\x00" in text or "\ufeff" in text or
                re.search(r"\x60|\$readmem[hb]|\$fopen|\$system|\$include",text)):
            raise ValueError("Use self-contained modules without preprocessor directives or external files")
        members.append(dict(path=path,sha256=sha256(raw).hexdigest(),size=len(raw)))
        parts.append(raw+b"\n")
    data=b"".join(parts)
    return dict(members=members,unit_sha256=sha256(data).hexdigest(),
                order_sha256=sha256_json(members),size=len(data)),data


def inspect(root,paths,output=None):
    record,data=project(root,paths)
    match=None
    if output is not None:
        src=_safe_relative(root,output,must_exist=True)
        if Path(output).suffix!=".sv" or src in {_safe_relative(root,p) for p in paths}:
            raise ValueError("Use a distinct .sv projection")
        match=src.is_file() and src.stat().st_size==len(data) and src.read_bytes()==data
    return dict(record,status="failed" if match is False else "report-only",
                matches=match,commands_launched=False,signoff=False)


def bind(root,goal,subjects):
    units=goal.get("source_units",{})
    if not units:
        return {}
    if not isinstance(units,dict) or set(units)-subjects.keys():
        raise ValueError("Unknown source unit subject")
    records={}
    outputs={s["path"] for s in subjects.values()}
    for name,paths in units.items():
        subject=subjects[name]
        record=inspect(root,paths,subject["path"])
        if (not record["matches"] or record["unit_sha256"]!=subject["digest"]
                or outputs.intersection(paths)):
            raise ValueError("Stale or recursive source unit: "+name)
        records[name]=record
    return records
