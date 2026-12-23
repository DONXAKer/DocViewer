import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect

from app import main
from scripts import launch


def test_local_start_migrates_and_serves_project_root(tmp_path, monkeypatch):
    folder = tmp_path / "Каталог проектов"
    folder.mkdir()
    database = "sqlite:///" + str(tmp_path / "launcher.db")
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("DOCVIEWER_PORT", "9876")
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(tmp_path))
    monkeypatch.setattr(main.projects, "listing", list)
    monkeypatch.setattr(launch, "socket", MagicMock())
    monkeypatch.setattr(launch, "Thread", MagicMock())
    server = MagicMock()
    monkeypatch.setattr(launch.uvicorn, "run", server)
    with monkeypatch.context() as offline:
        offline.setattr(launch, "ready", lambda url: False)
        launch.serve(str(folder))
    server.assert_called_once_with("app.main:app", host="127.0.0.1", port=9876)
    assert os.environ["DOCVIEWER_PROJECTS"] == str(folder.resolve())
    engine = create_engine(database)
    try:
        assert inspect(engine).has_table("projects")
        monkeypatch.setattr(main, "engine", engine)
        with TestClient(main.app) as client:
            assert client.get("/api/projects/folders").json()["path"] == str(
                folder.resolve()
            )
            assert client.get("/api/examples/demo").content.startswith(b"PK")
        monkeypatch.setattr(
            launch.httpx, "Client", lambda **kwargs: TestClient(main.app)
        )
        assert launch.ready("http://testserver/")
    finally:
        engine.dispose()


def test_existing_server_is_reused(monkeypatch):
    monkeypatch.setenv("DOCVIEWER_PORT", "8765")
    monkeypatch.setattr(launch, "ready", lambda url: True)
    browser = MagicMock()
    monkeypatch.setattr(launch.webbrowser, "open", browser)
    launch.serve(None)
    browser.assert_called_once_with("http://127.0.0.1:8765/")


@pytest.mark.parametrize("pick", [True, False])
def test_scan_launcher_preserves_windows_path(monkeypatch, pick):
    folder = r"D:\Мои проекты\Shop"
    monkeypatch.setattr(sys, "argv", ["launch", "scan", "" if pick else folder])
    choose = MagicMock(return_value=folder)
    monkeypatch.setattr(launch, "choose_folder", choose)
    call = MagicMock(return_value=0)
    monkeypatch.setattr(launch.subprocess, "call", call)
    with pytest.raises(SystemExit) as result:
        launch.main()
    assert result.value.code == 0
    assert choose.called == pick
    call.assert_called_once_with(
        [sys.executable, "-m", "scanner", folder, "--incremental", "--open"]
    )


@pytest.mark.parametrize("old", ["missing", "server", "frontend"])
def test_launch_wont_reuse_incompatible_server(monkeypatch, old):
    mock = MagicMock()

    def get(url):
        if url.endswith("/api/catalog"):
            return launch.httpx.Response(200, json={"revision": 1, "nodes": []})
        if url.endswith("/api/status"):
            if old == "missing":
                return launch.httpx.Response(404)
            running = {
                **launch.LOADED,
                ("backend" if old == "server" else "frontend"): "old",
            }
            return launch.httpx.Response(
                200, json={"running": running, "installed": launch.LOADED}
            )
        return launch.httpx.Response(200, text="<title>DocViewer</title>")

    mock.return_value.__enter__.return_value.get.side_effect = get
    monkeypatch.setattr(launch.httpx, "Client", mock)
    browser = MagicMock()
    monkeypatch.setattr(launch.webbrowser, "open", browser)
    with pytest.raises(RuntimeError, match="Ctrl"):
        launch.serve(None)
    browser.assert_not_called()


def test_status_distinguishes_files_on_disk(monkeypatch):
    changed = {**launch.LOADED, "backend": "other"}
    monkeypatch.setattr(main, "installed", lambda: changed)
    with TestClient(main.app) as client:
        response = client.get("/api/status")
        assert response.json() == {"running": launch.LOADED, "installed": changed}
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/app.js").headers["cache-control"] == "no-store"


def test_desktop_folder_approval(tmp_path, monkeypatch):
    from app import projects

    root = tmp_path / "root"
    root.mkdir()
    other = tmp_path / "Другой проект"
    other.mkdir()
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(root))
    monkeypatch.setattr(projects, "desktop_folders", None)
    picker = MagicMock(return_value=MagicMock(returncode=0, stdout=str(other) + "\n"))
    monkeypatch.setattr(projects.subprocess, "run", picker)
    url = "/api/projects/pick-folder"
    origin = "http://127.0.0.1:8765"
    headers = {"origin": origin, "x-docviewer-picker": "1"}
    with TestClient(main.app, base_url=origin, client=("127.0.0.1", 5000)) as client:
        assert client.post(url, headers=headers).json() == {"native": False}
        monkeypatch.setattr(projects, "listing", list)
        projects.enable_desktop_picker()
        assert client.post(url).status_code == 403
        assert (
            client.post(
                url, headers={**headers, "origin": "http://example.org"}
            ).status_code
            == 403
        )
        picker.assert_not_called()
        assert client.post(url, headers=headers).json() == {
            "native": True,
            "path": str(other.resolve()),
        }
        assert projects.folder_path(str(other))[0] == other.resolve()
        with pytest.raises(projects.HTTPException):
            projects.folder_path(str(other.parent))
        picker.return_value.stdout = "\n"
        assert client.post(url, headers=headers).json() == {
            "native": True,
            "path": None,
        }
        picker.return_value.returncode = 1
        assert client.post(url, headers=headers).json() == {"native": False}
        monkeypatch.setattr(
            projects, "listing", lambda: [{"folder": str(other.resolve())}]
        )
        projects.enable_desktop_picker()
        assert projects.folder_path(str(other))[0] == other.resolve()


def test_portable_opens_site_without_prompt(monkeypatch):
    import runpy

    serve = MagicMock()
    monkeypatch.setattr(launch, "serve", serve)
    monkeypatch.setattr(launch, "choose_folder", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(sys, "argv", ["portable", "--start"])
    runpy.run_path(
        str(Path(launch.__file__).with_name("portable.py")), run_name="__main__"
    )
    serve.assert_called_once_with(None)
