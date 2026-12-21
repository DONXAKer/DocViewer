import io
import json
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import main, projects
from app.catalog import catalog, merge, unpack
from app.storage import metadata
from scanner import review
from scanner.__main__ import run


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    front, api = root / "apps/web", root / "team/backend"
    front.mkdir(parents=True)
    api.mkdir(parents=True)
    (front / "package.json").write_text('{"name":"web","scripts":{"dev":"vite"}}')
    (front / "index.ts").write_text("fetch('/invoices')")
    (api / "requirements.txt").write_text("fastapi")
    (api / "main.py").write_text(
        'app=FastAPI()\n@app.get("/invoices")\ndef invoices(): pass'
    )
    (api / "README.md").write_text("# Billing")
    (api / "db.sql").write_text("CREATE TABLE invoices(id int);")
    (api / ".env").write_text("PASSWORD=NOT_FOR_EXPORT")
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(root))
    monkeypatch.delenv("DOCVIEWER_AI_URL", raising=False)
    monkeypatch.delenv("DOCVIEWER_AI_MODEL", raising=False)
    monkeypatch.setattr(review, "local_settings", dict)
    engine = create_engine("sqlite:///" + str(tmp_path / "db"))
    metadata.create_all(engine)
    for module in (main, projects):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as client:
        yield client, root
    engine.dispose()


def create(client, root):
    response = client.post(
        "/api/projects", json={"name": "Workspace", "folder": str(root)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def service(model, sid="backend"):
    return next(n for n in model["nodes"] if n["id"] == "service:" + sid)


def test_nested_edits_exports_and_rescan(workspace):
    client, root = workspace
    model = create(client, root)
    pid = model["id"]
    out = root / "docviewer-output"
    child = root / "team/backend/docviewer-output"
    assert model["folders"] == {
        "service:web": "apps/web",
        "service:backend": "team/backend",
    }
    assert (child / "DocViewer.html").exists()
    assert not (child / "services/web").exists()
    assert any(
        e["source"] == "service:web" and e["target"] == "service:backend"
        for e in json.loads((child / "architecture.json").read_text())["edges"]
    )
    payload = {
        "service": "service:backend",
        "project": pid,
        "revision": 1,
        "description": "Счета",
        "domain": "Финансы",
        "others": ["service:web"],
    }
    response = client.patch("/api/services", json=payload)
    assert response.status_code == 200, response.text
    assert client.patch("/api/services", json=payload).status_code == 409
    assert (
        client.get(
            "/api/export/project", params={"project": pid, "revision": 1}
        ).status_code
        == 409
    )
    for folder in (child, out):
        assert (
            yaml.safe_load((folder / "services/backend/service.yaml").read_text())[
                "description"
            ]
            == "Счета"
        )
        assert "Финансы" in (folder / "DocViewer.html").read_text()
    (root / "team/backend/README.md").write_text("# New title")
    second = client.post(f"/api/projects/{pid}/rescan").json()
    assert service(second)["description"] == "Счета"
    assert service(second, "web")["domain"] == "Финансы"
    archive = client.get("/api/export/project", params={"project": pid, "revision": 3})
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        assert {
            "services/backend/service.yaml",
            "architecture.json",
            "DocViewer.html",
            "viewer-import.zip",
        } <= set(bundle.namelist())
        assert not any(b"NOT_FOR_EXPORT" in bundle.read(n) for n in bundle.namelist())
        restored = catalog(
            merge({}, unpack([("viewer-import.zip", bundle.read("viewer-import.zip"))]))
        )
        assert restored["nodes"] == second["nodes"]
    change = client.patch(
        "/api/services",
        json={**payload, "revision": 3, "domain": "", "description": "", "others": []},
    )
    assert service(change.json())["domain"] == ""
    assert service(change.json(), "web")["domain"] == "Финансы"
    assert (
        service(client.post(f"/api/projects/{pid}/rescan").json())["description"] == ""
    )


def test_manual_field_conflict_and_protection(workspace):
    client, root = workspace
    pid = create(client, root)["id"]
    url = f"/api/projects/{pid}/rescan"
    path = "docviewer-output/services/backend/service.yaml"
    nested = root / "team/backend" / path
    parent = root / path

    def write(path, **fields):
        path.write_text(
            yaml.safe_dump(
                {**yaml.safe_load(path.read_text()), **fields}, allow_unicode=True
            )
        )

    write(nested, description="Вручную")
    write(parent, domain="Счета")
    assert (
        client.patch(
            "/api/services",
            json={
                "project": pid,
                "service": "service:backend",
                "revision": 1,
                "domain": "Test",
            },
        ).status_code
        == 422
    )
    for _ in range(2):
        response = client.post(url)
        assert response.status_code == 200, response.text
        assert service(response.json())["description"] == "Вручную"
        assert service(response.json())["domain"] == "Счета"
    write(nested, description="A")
    write(parent, description="B")
    assert client.post(url).status_code == 422
    assert yaml.safe_load(nested.read_text())["description"] == "A"
    assert yaml.safe_load(parent.read_text())["description"] == "B"
    write(nested, description="B", dependencies=[{"service": "web"}])
    assert client.post(url).status_code == 422
    assert yaml.safe_load(nested.read_text())["dependencies"] == [{"service": "web"}]


def test_nested_rollback_and_independent_scan(workspace, monkeypatch):
    client, root = workspace
    standalone = root / "apps/web"
    run([str(standalone), "--no-ai", "--non-interactive"])
    saved = (standalone / "docviewer-output/architecture.json").read_bytes()
    pid = create(client, root)["id"]
    assert (standalone / "docviewer-output/architecture.json").read_bytes() == saved
    child = root / "team/backend/docviewer-output/architecture.json"
    old = child.read_bytes()

    def fail(*args):
        raise ValueError("rollback")

    monkeypatch.setattr(projects, "store_project", fail)
    assert (
        client.patch(
            "/api/services",
            json={
                "project": pid,
                "service": "service:backend",
                "revision": 1,
                "domain": "New",
            },
        ).status_code
        == 422
    )
    assert child.read_bytes() == old
    assert client.get("/api/projects/" + pid).json()["revision"] == 1


def test_generation_is_opt_in_and_does_not_save(workspace, monkeypatch):
    client, root = workspace
    calls = []

    def request(self, path, payload=None):
        calls.append((path, payload))
        if not payload:
            return {"data": [{"id": "test"}]}
        return {"choices": [{"message": {"content": "Выставляет счета."}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    pid = create(client, root)["id"]
    assert not calls
    payload = {"service": "service:backend", "project": pid, "revision": 1}
    response = client.post("/api/services/describe", json=payload)
    assert response.json() == {"description": "Выставляет счета."}
    data = calls[-1][1]["messages"][1]["content"]
    assert "GET /invoices" in data and "service:web" in data
    assert "NOT_FOR_EXPORT" not in data and str(root) not in data
    assert (
        service(client.get("/api/projects/" + pid).json())["description"] == "Billing"
    )
    monkeypatch.setenv("DOCVIEWER_AI_URL", "https://example.org/v1")
    assert client.post("/api/services/describe", json=payload).status_code == 503
    assert len(calls) == 2


def test_scan_progress_while_reading(workspace, monkeypatch):
    client, root = workspace
    entered, release = Event(), Event()
    original_read = type(root).read_text

    def read(path, *args, **kwargs):
        if path.name == "main.py":
            entered.set()
            assert release.wait(5)
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(type(root), "read_text", read)
    token = uuid.uuid4().hex
    with ThreadPoolExecutor() as pool:
        result = pool.submit(
            client.post,
            "/api/projects?progress_id=" + token,
            json={"name": "Test", "folder": str(root)},
        )
        try:
            assert entered.wait(5)
            status = client.get("/api/projects/progress/" + token).json()
            assert status["stage"] == "Чтение файлов"
            assert status["current"].endswith("main.py")
            assert 0 < status["done"] < status["total"]
        finally:
            release.set()
        assert result.result().status_code == 200
    assert client.get("/api/projects/progress/" + token).json() is None


def test_ambiguous_contract_is_not_a_link(workspace):
    client, root = workspace
    other = root / "apps" / "other"
    other.mkdir()
    (other / "main.py").write_text(
        'app=FastAPI()\n@app.get("/invoices")\ndef get_all(): pass'
    )
    assert not any(e["kind"] == "call" for e in create(client, root)["edges"])


def test_local_model_settings_are_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("DOCVIEWER_AI_URL", raising=False)
    monkeypatch.delenv("DOCVIEWER_AI_MODEL", raising=False)
    monkeypatch.setattr(review, "__file__", str(tmp_path / "scanner/review.py"))
    (tmp_path / ".env").write_text(
        "DOCVIEWER_AI_URL=http://127.0.0.1:11435/v1\nDOCVIEWER_AI_MODEL='demo'\n"
    )
    model = review.ModelClient(tmp_path, [])
    assert model.config.model == "demo"
    assert model.config.base_url.endswith(":11435/v1")
    (tmp_path / "config.yaml").write_text("ai:\n  model: other\n")
    assert review.ModelClient(tmp_path, []).config.model == "other"
    assert review.ModelClient(tmp_path, [], model="explicit").config.model == "explicit"
