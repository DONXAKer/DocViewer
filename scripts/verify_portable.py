"""Smoke-test the packaged application outside the source checkout."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .package_portable import ROOT


def verify():
    with TemporaryDirectory() as temp:
        with ZipFile(ROOT / "dist/DocViewer-Portable.zip") as archive:
            for name in archive.namelist():
                path = Path(name)
                if (
                    path.parts[0] != "DocViewer"
                    or ".." in path.parts
                    or "docviewer-output" in path.parts
                    or path.name == ".env"
                    or path.suffix in {".sqlite", ".db", ".pyc"}
                ):
                    raise ValueError(f"Unexpected archive entry: {name}")
            for launcher in ("Start.command", "Start.cmd"):
                info = archive.getinfo("DocViewer/" + launcher)
                if not info.file_size:
                    raise ValueError(f"Empty launcher: {launcher}")
                if launcher == "Start.command" and not (
                    info.external_attr >> 16 & 0o111
                ):
                    raise ValueError("Start.command needs execute permission")
            archive.extractall(temp)

        root = Path(temp) / "DocViewer"
        env = {
            **os.environ,
            "PYTHONPATH": "",
            "DATABASE_URL": "sqlite:///docviewer.db",
            "DOCVIEWER_HOME": str(Path(temp) / "state"),
            "DOCVIEWER_PROJECTS": temp,
        }
        for args in (
            ["-m", "alembic", "upgrade", "head"],
            [
                "-c",
                """
from fastapi.testclient import TestClient
from app.main import app
from scripts import launch, portable

with TestClient(app) as client:
    for url in ("/", "/app.js", "/index.css", "/api/catalog", "/api/demo"):
        response = client.get(url)
        response.raise_for_status()
        assert response.content, url
    status = client.get("/api/status").json()
    assert status["running"] == status["installed"]
    assert status["running"]["frontend"]
""",
            ],
        ):
            subprocess.run([sys.executable, *args], cwd=root, env=env, check=True)


if __name__ == "__main__":
    verify()
