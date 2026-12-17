"""Offline integrity check for an extracted FPGAFlow IP delivery. No project imports."""
import hashlib
import json
from pathlib import Path
import zipfile

RIGHTS = ("FPGAFlow-LICENSE.txt", "FPGAFlow-NOTICES.txt")


def _digest(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(directory):
    base = Path(directory).resolve(strict=True)
    if any(not entry.is_file() or entry.is_symlink() for entry in base.iterdir()):
        raise ValueError("Unexpected directory or link")
    names = {p.name for p in base.iterdir()} - {"delivery.zip"}
    hashes = {}
    for name in names:
        with (base / name).open("rb") as stream:
            hashes[name] = _digest(stream)
    manifest = json.loads((base / "delivery.json").read_text(encoding="utf-8"))
    acceptance = json.loads((base / "acceptance.json").read_text(encoding="utf-8"))
    artifacts = manifest["artifacts"]
    expected = {"delivery.json", "acceptance.json", "verify.py", "SHA256SUMS"}
    notices = manifest.get("fpga_flow_notices", {})
    if "fpga_flow_notices" in manifest:
        if (not isinstance(notices, dict) or set(notices) != set(RIGHTS)
                or any(hashes.get(name) != notices[name] for name in RIGHTS)):
            raise ValueError("Missing or changed FPGAFlow notices")
        expected.update(RIGHTS)
    expected.update(item["filename"] for item in artifacts)
    if not artifacts or names != expected or len(names) != len(artifacts) + 4 + len(notices):
        raise ValueError("Unexpected or missing delivery files")
    checks = "".join(f"{hashes[n]}  {n}\n" for n in sorted(names - {"SHA256SUMS"}))
    if (base / "SHA256SUMS").read_bytes() != checks.encode():
        raise ValueError("SHA256SUMS mismatch")
    if (manifest["acceptance_sha256"] != hashes["acceptance.json"]
            or manifest["source"]["snapshot_sha256"] != acceptance["snapshot_sha256"]
            or manifest["version"] != acceptance["version"]
            or any(item["sha256"] != hashes[item["filename"]] for item in artifacts)):
        raise ValueError("Delivery manifest mismatch")
    archive = base / "delivery.zip"
    if archive.exists():
        with zipfile.ZipFile(archive) as data:
            if sorted(data.namelist()) != sorted(names):
                raise ValueError("ZIP inventory mismatch")
            for name in names:
                with data.open(name) as stream:
                    if _digest(stream) != hashes[name]:
                        raise ValueError(f"ZIP content mismatch: {name}")
    return {"status": "pass", "scope": "integrity_only", "files": len(names),
            "delivery_id": manifest["delivery_id"], "archive_checked": archive.exists()}


if __name__ == "__main__":
    print(json.dumps(verify(Path(__file__).parent)))
