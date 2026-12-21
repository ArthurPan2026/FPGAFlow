"""Check the wheel and source distribution against a clean source checkout."""
from email.parser import BytesParser
from pathlib import Path
import sys
import tarfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def inspect(dist):
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf8"))
    version = cfg["project"]["version"]
    wheel, = dist.glob("fpga_flow-*.whl")
    source, = dist.glob("fpga_flow-*.tar.gz")
    base = "fpga_flow-" + version
    require(wheel.name == base + "-py3-none-any.whl" and source.name == base + ".tar.gz",
            "Unexpected distribution names")
    package = ROOT / "src" / "fpga_flow"
    files = {p.relative_to(package.parent).as_posix(): p for p in package.rglob("*")
             if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    with zipfile.ZipFile(wheel) as z:
        names = set(z.namelist())
        require(len(names) == len(z.namelist()), "Duplicate wheel entry")
        prefix = base + ".dist-info/"
        actual = {p for p in names if not p.startswith(prefix)}
        require(actual == files.keys(), f"Wheel mismatch: {sorted(actual ^ files.keys())}")
        require(z.read(prefix + "licenses/LICENSE") == (ROOT / "LICENSE").read_bytes(), "License mismatch")
        meta = BytesParser().parsebytes(z.read(prefix + "METADATA"))
        require(meta["Name"] == "fpga-flow" and meta["Version"] == version, "Metadata mismatch")
        for name, path in files.items():
            require(z.read(name) == path.read_bytes(), f"Changed wheel content: {name}")
    with tarfile.open(source,"r:gz") as archive:
        entries = set()
        for member in archive:
            if member.isdir():
                continue
            require(member.isfile() and member.name.startswith(base + "/"), "Unexpected archive entry")
            name = member.name[len(base)+1:]
            require(name not in entries and ".." not in Path(name).parts and not Path(name).is_absolute(),
                    f"Invalid archive path: {name}")
            entries.add(name)
            if name in ("setup.cfg","PKG-INFO") or name.startswith("src/fpga_flow.egg-info/"):
                continue
            src = ROOT/name
            require(src.is_file() and archive.extractfile(member).read() == src.read_bytes(),
                    f"Source mismatch: {name}")
        required = {"src/"+s for s in files} | {"pyproject.toml","LICENSE","README.md",
            "README.zh-CN.md","CHANGELOG.md","CHANGELOG.zh-CN.md","examples/offline_review.py",
            "scripts/check_docs.py","scripts/check_distribution.py"}
        require(not required-entries, f"Missing source files: {sorted(required-entries)}")
        for tree in ("docs","tests","examples","scripts","skills",".agents"):
            for path in (ROOT/tree).rglob("*"):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix in {
                    ".md",".drawio",".svg",".example",".py",".tcl",".json",".toml"
                }:
                    require(path.relative_to(ROOT).as_posix() in entries, f"Missing source file: {path}")
    print(f"Verified fpga-flow {version}, {len(files)} package files, {len(entries)} sdist files")


if __name__ == "__main__":
    inspect(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/"dist")
