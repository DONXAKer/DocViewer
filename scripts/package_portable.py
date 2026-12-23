"""Allowlist application files only. Do not copy local environments or user data."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]


def build():
    dest = ROOT / "dist/DocViewer-Portable.zip"
    dest.parent.mkdir(exist_ok=True)
    entries = [
        ROOT / name
        for name in (
            "README.md",
            "START-HERE.md",
            "docs/service-interfaces.md",
            "docs/service-internals.md",
            "Start.command",
            "Start.cmd",
            ".env.example",
            "alembic.ini",
            "requirements.txt",
            "requirements-scanner.txt",
            "scripts/portable.py",
            "scripts/launch.py",
            "web/dist/index.html",
            "web/dist/build.txt",
            "web/dist/app.js",
            "web/dist/index.css",
        )
    ]
    for folder in ("app", "scanner", "migrations"):
        entries.extend((ROOT / folder).rglob("*.py"))
    entries.extend(
        p
        for folder in ("demo", "template")
        for p in (ROOT / "examples" / folder).rglob("*")
        if p.suffix in {".yaml", ".md", ".puml"}
    )
    with ZipFile(dest, "w", compression=ZIP_DEFLATED) as bundle:
        for file in sorted(entries):
            if file.is_symlink() or file.resolve() != file:
                raise ValueError(file)
            bundle.write(file, "DocViewer/" + file.relative_to(ROOT).as_posix())
    return dest


if __name__ == "__main__":
    print(build())
