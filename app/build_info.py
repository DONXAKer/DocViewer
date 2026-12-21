"""Identify the loaded server separately from the files currently installed."""

from hashlib import sha256
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def installed():
    backend = sha256()
    for folder in ("app", "scanner"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            backend.update(path.relative_to(ROOT).as_posix().encode())
            backend.update(path.read_bytes().replace(b"\r\n", b"\n"))
    marker = ROOT / "web/dist/build.txt"
    return {
        "backend": backend.hexdigest()[:12],
        "frontend": marker.read_text(encoding="utf-8").strip()
        if marker.is_file()
        else None,
    }


LOADED = installed()
