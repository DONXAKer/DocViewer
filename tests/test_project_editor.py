import io
import json
import shutil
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


def test_slow_router_timeout_and_errors(workspace, monkeypatch):
    import httpx

    client, root = workspace
    pid = create(client, root)["id"]
    payload = {"service": "service:backend", "project": pid, "revision": 1}
    monkeypatch.delenv("DOCVIEWER_AI_TIMEOUT", raising=False)
    monkeypatch.setattr(
        review,
        "local_settings",
        lambda: {"DOCVIEWER_AI_MODEL": "local-model", "DOCVIEWER_AI_TIMEOUT": "1200"},
    )

    def delayed(self, request, **kwargs):
        assert request.extensions["timeout"]["read"] == 1200
        assert request.extensions["timeout"]["connect"] == 5
        raise httpx.ReadTimeout("internal", request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", delayed)
    r = client.post("/api/services/describe", json=payload)
    assert r.status_code == 504
    assert "1200 с" in r.json()["detail"]
    assert "internal" not in r.text

    def missing(self, request, **kwargs):
        return httpx.Response(404, request=request, text="internal")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", missing)
    r = client.post("/api/services/describe", json=payload)
    assert r.status_code == 502 and "HTTP 404" in r.json()["detail"]
    assert "internal" not in r.text


def test_object_merge_rescan_export_and_undo(workspace):
    client, root = workspace
    pid = create(client, root)["id"]
    url = "/api/objects/merge"
    payload = {
        "project": pid,
        "revision": 1,
        "source": "service:web",
        "target": "service:backend",
    }
    assert (
        client.post(url, json={**payload, "target": "service:web"}).status_code == 422
    )
    response = client.post(url, json=payload)
    assert response.status_code == 200, response.text
    assert client.post(url, json=payload).status_code == 409
    model = response.json()
    assert service(model)["aliases"] == ["service:web"]
    assert not any(e["source"] == e["target"] for e in model["edges"])
    out = root / "docviewer-output"
    assert yaml.safe_load((out / "services/backend/service.yaml").read_text())[
        "object_merges"
    ] == [{"duplicate": "service:web", "primary": "service:backend"}]
    assert (out / "services/web/service.yaml").exists()
    changed = client.patch(
        "/api/services",
        json={
            "project": pid,
            "revision": 2,
            "service": "service:backend",
            "description": "Мои счета",
        },
    )
    assert changed.status_code == 200, changed.text
    second = client.post(f"/api/projects/{pid}/rescan").json()
    assert service(second)["aliases"] == ["service:web"]
    assert service(second)["description"] == "Мои счета"
    restored = catalog(
        merge(
            {},
            unpack([("viewer-import.zip", (out / "viewer-import.zip").read_bytes())]),
        )
    )
    assert restored["nodes"] == second["nodes"]
    assert restored["edges"] == second["edges"]
    result = client.post(url, json={**payload, "revision": 4, "undo": True})
    assert result.status_code == 200, result.text
    assert service(result.json(), "web")
    assert service(result.json())["description"] == "Мои счета"
    assert any(
        e["source"] == "service:web" and e["target"] == "service:backend"
        for e in result.json()["edges"]
    )


def test_source_investigation_review_cache_export(workspace, monkeypatch):
    client, root = workspace
    api = root / "team/backend"
    (api / "billing.py").write_text(
        "def issue(): return 'invoice'\npassword = 'DONT_SEND'\n"
    )
    (api / "link.py").symlink_to(root / "apps/web/index.ts")
    project = create(client, root)
    calls = []
    monkeypatch.setenv("DOCVIEWER_AI_MODEL", "test")

    def request(self, path, payload):
        content = payload["messages"][1]["content"]
        assert (
            "NOT_FOR_EXPORT" not in content
            and "DONT_SEND" not in content
            and "fetch(" not in content
        )
        calls.append(content)
        if len(calls) % 2:
            answer = {
                "actions": [
                    {"tool": "find_definition", "query": "issue"},
                    {"tool": "read_file", "path": "../.env"},
                    {"tool": "read_file", "path": "team/backend/link.py"},
                ]
            }
        else:
            assert "team/backend/billing.py:1 def issue" in content
            link = {
                "source": "service:backend",
                "target": "service:web",
                "label": "Счета",
                "evidence": "team/backend/billing.py:1",
            }
            answer = {
                "summary": "Выставляет счета",
                "processes": ["Обработка счёта"],
                "sources": ["team/backend/billing.py:1", "made-up:1"],
                "connections": [
                    {**link, "evidence": "bad:5"},
                    link,
                    {**link, "target": "service:unknown"},
                ],
            }
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    selection = {
        "project": project["id"],
        "object_id": "service:backend",
        "revision": 1,
    }
    url = "/api/analysis/preview"
    response = client.post(url, json=selection)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["report"]["sources"] == ["team/backend/billing.py:1"]
    assert len(data["report"]["connections"]) == 1
    assert client.post(url, json=selection).json()["reused"] == 2
    assert len(calls) == 2
    assert client.post(url, json={**selection, "refresh": True}).json()["reused"] == 0
    assert len(calls) == 4
    out = root / "docviewer-output"
    report = out / "services/backend/ai-analysis.json"
    assert not report.exists()
    body = {**selection, "token": data["token"], "connections": [0]}
    response = client.post("/api/analysis/apply", json=body)
    assert response.status_code == 200, response.text
    assert service(response.json())["description"] == "Billing"
    assert any(e["kind"] == "confirmed" for e in response.json()["edges"])
    assert client.post("/api/analysis/apply", json=body).status_code == 409
    assert json.loads(report.read_text())["summary"] == "Выставляет счета"
    rescan = client.post("/api/projects/" + project["id"] + "/rescan")
    assert rescan.status_code == 200, rescan.text
    assert service(rescan.json())["analysis"]["summary"] == "Выставляет счета"
    assert any(e["kind"] == "confirmed" for e in rescan.json()["edges"])
    exported = client.get("/api/export/project", params={"project": project["id"]})
    with zipfile.ZipFile(io.BytesIO(exported.content)) as bundle:
        assert "services/backend/business-processes.md" in bundle.namelist()
        restored = catalog(
            merge({}, unpack([("viewer-import.zip", bundle.read("viewer-import.zip"))]))
        )
        assert service(restored)["analysis"] == data["report"]
        assert all(b"DONT_SEND" not in bundle.read(n) for n in bundle.namelist())

    # A new computer has neither the original absolute path nor its scanner state.
    moved = root.parent / "moved"
    shutil.copytree(root, moved, ignore=shutil.ignore_patterns("link.py"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(moved))
    monkeypatch.setenv("DOCVIEWER_HOME", str(root.parent / "new-state"))
    reopened = client.post(
        "/api/projects", json={"name": "Transferred", "folder": str(moved)}
    )
    assert reopened.status_code == 200, reopened.text
    assert service(reopened.json())["analysis"] == data["report"]
    assert any(e["kind"] == "confirmed" for e in reopened.json()["edges"])


def test_db_investigation_changed_sources(workspace, monkeypatch):
    client, root = workspace
    project = create(client, root)
    db = next(n for n in project["nodes"] if n["kind"] == "db")
    monkeypatch.setenv("DOCVIEWER_AI_MODEL", "demo")

    def request(self, path, payload):
        text = payload["messages"][1]["content"]
        assert "invoices" in text and "CREATE TABLE" in text
        answer = {"summary": "Содержит счета", "sources": ["team/backend/db.sql:1"]}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    selection = {"project": project["id"], "object_id": db["id"], "revision": 1}
    preview = client.post("/api/analysis/preview", json=selection).json()
    sql = root / "team/backend/db.sql"
    sql.write_text(sql.read_text() + "\n-- changed")
    assert (
        client.post(
            "/api/analysis/apply", json={**selection, "token": preview["token"]}
        ).status_code
        == 409
    )
    other = client.post("/api/analysis/preview", json=selection).json()
    assert other["reused"] == 0
    result = client.post(
        "/api/analysis/apply", json={**selection, "token": other["token"]}
    )
    assert result.status_code == 200, result.text
    assert result.json()["analyses"][db["id"]]["summary"] == "Содержит счета"
    assert list((root / "docviewer-output/databases").glob("*/ai-analysis.json"))


def wait_job(client, job_id):
    for _ in range(300):
        job = client.get("/api/analysis/jobs/" + job_id).json()
        if job["state"] not in {"queued", "running", "pausing"}:
            return job
        Event().wait(0.01)
    pytest.fail("Background job did not finish")


def test_staged_analysis_background_resume(workspace, monkeypatch):
    client, root = workspace
    api = root / "team/backend"
    (api / "main.py").write_text(
        'app=FastAPI()\n@app.get("/invoices")\ndef invoices(): return issue()\n'
    )
    (api / "billing.py").write_text("def issue(): return persist()\n")
    (api / "repo.py").write_text("def persist(): return 42\n")
    (api / "jobs.py").write_text(
        "@app.task()\ndef handle(): return issue()\n@repeat_every(seconds=30)\ndef scheduled(): return issue()\n"
    )
    selection = {
        "project": create(client, root)["id"],
        "object_id": "service:backend",
        "revision": 1,
        "full": True,
    }
    started, release = Event(), Event()
    calls = []

    def request(self, path, payload):
        query = payload["messages"][1]["content"]
        calls.append(query)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        reference = next(
            line.split()[0]
            for line in query.splitlines()
            if line.startswith("team/backend/") and ":" in line
        )
        answer = {"summary": "Проверены счета", "sources": [reference]}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    monkeypatch.setenv("DOCVIEWER_AI_MODEL", "demo")
    url = "/api/analysis/jobs"
    try:
        submitted = client.post(url, json=selection)
        assert submitted.status_code == 202, submitted.text
        job_id = submitted.json()["id"]
        assert started.wait(3)
        assert client.post(url, json=selection).json()["id"] == job_id
        assert client.get(url, params={"project": "different"}).json() == []
        saved = client.get(url, params={"project": selection["project"]}).json()[0]
        assert saved["state"] == "running"
        assert saved["status"]["total"] == 3
        assert client.delete(url + "/" + job_id).json()["state"] == "pausing"
    finally:
        release.set()
    assert wait_job(client, job_id)["state"] == "paused"
    assert len(calls) == 1
    assert "def persist()" in calls[0]
    with TestClient(main.app) as another:
        second = another.post(url, json=selection).json()["id"]
    job = wait_job(client, second)
    assert job["state"] == "ready", job
    data = job["result"]
    assert data["reused"] == 1
    assert len(data["report"]["traces"]) == 3
    assert data["report"]["coverage"] == {
        "API": 1,
        "Обработчики очередей": 1,
        "Планировщики": 1,
        "Схема и миграции": 1,
        "Код и конфигурация": 1,
    }
    assert data["files"] == data["indexed"]
    assert "Объедини результаты" in calls[-1]
    result = client.post(
        "/api/analysis/apply", json={**selection, "token": data["token"]}
    )
    assert result.status_code == 200, result.text
    assert client.get(url, params={"project": selection["project"]}).json() == []
    assert service(result.json())["analysis"]["traces"] == data["report"]["traces"]


def test_bot_description_context_uses_confirmed_behavior(workspace):
    from app.service_editor import service_context
    from scanner.investigate import Explorer, index_sources
    from scanner.staged import plan, trace

    client, root = workspace
    (root / "team/backend/Bot.java").write_text("""
import com.pengrad.telegrambot.TelegramBot;
class Bot {
    void start() {
        bot.setUpdatesListener(updates -> {
            lookupCompany();
            return 0;
        });
    }
    void lookupCompany() {
        bot.execute(new SendMessage(id, company));
    }
}
""")
    model = create(client, root)
    item = service(model)
    ctx = service_context(model, item)
    assert any("external:telegram" in v and "Получение" in v for v in ctx["incoming"])
    assert any("external:telegram" in v and "Отправка" in v for v in ctx["outgoing"])
    assert "jobs" not in ctx and "domain" not in ctx
    item["analysis"] = {
        "summary": "Поиск компании",
        "processes": ["Проверяет доступ"],
        "sources": ["private.java:1"],
    }
    ctx = service_context(model, item)
    assert ctx["approved_analysis"] == {
        "summary": "Поиск компании",
        "processes": ["Проверяет доступ"],
    }
    index = index_sources(root, model, item["id"], None)
    entries, defs = plan(Explorer(index, model, item["id"]), None)
    _, path, line = next(e for e in entries if e[1].endswith("Bot.java"))
    assert "new SendMessage" in str(trace(index, defs, path, line, 8000))


def test_auto_description_reads_code_rejects_map_boilerplate_and_saves_only_text(
    workspace, monkeypatch
):
    client, root = workspace
    (root / "team/backend/main.py").write_text(
        'app=FastAPI()\n@app.get("/invoices")\ndef invoices(): return send_receipt()\n'
    )
    (root / "team/backend/billing.py").write_text(
        "def send_receipt(): return send_mail()\n"
    )
    model = create(client, root)
    selection = {"project": model["id"], "object_id": "service:backend", "revision": 1}
    calls = []

    def request(self, path, payload):
        query = payload["messages"][1]["content"]
        assert "NOT_FOR_EXPORT" not in query
        if "Описание сервиса\n" in query:
            assert "def send_receipt()" in query and "Отправка чека" in query
            assert "ID карты" not in query
            calls.append(query)
            answer = {
                "summary": "Входящих связей нет, список jobs пуст."
                if len(calls) == 1
                else "Отправляет клиенту чек по электронной почте.",
                "sources": ["team/backend/billing.py:1"],
            }
        else:
            refs = [
                line.split()[0]
                for line in query.splitlines()
                if line.startswith("team/backend/") and ":" in line
            ]
            answer = {
                "summary": "Выставление счетов",
                "processes": ["Отправка чека"],
                "sources": refs,
            }
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    monkeypatch.setenv("DOCVIEWER_AI_MODEL", "test")
    url = "/api/analysis/jobs"
    started = client.post(url, json={**selection, "description": True, "full": True})
    assert started.status_code == 202, started.text
    job = wait_job(client, started.json()["id"])
    assert job["state"] == "ready", job
    assert len(calls) == 2
    assert job["description"]
    data = job["result"]
    assert data["report"]["summary"] == "Отправляет клиенту чек по электронной почте."
    assert data["excerpts"] == {
        "team/backend/billing.py:1": "def send_receipt(): return send_mail()"
    }
    assert (
        service(client.get("/api/projects/" + model["id"]).json())["description"]
        == "Billing"
    )
    edit = "Отправляет покупателю чек по электронной почте."
    result = client.post(
        "/api/analysis/apply",
        json={**selection, "token": data["token"], "edited_description": edit},
    )
    assert result.status_code == 200, result.text
    assert service(result.json())["description"] == edit
    assert "analysis" not in service(result.json())
    assert result.json()["edges"] == model["edges"]
    assert (
        service(client.post("/api/projects/" + model["id"] + "/rescan").json())[
            "description"
        ]
        == edit
    )


def test_accept_more_than_fifty_connections_across_reports(workspace, monkeypatch):
    client, root = workspace
    (root / "team/backend/db.sql").write_text(
        "".join(f"CREATE TABLE sample_{i} (id INT);\n" for i in range(52))
    )
    model = create(client, root)
    targets = [n["id"] for n in model["nodes"] if n["kind"] == "table"]
    assert len(targets) == 52
    pid = model["id"]
    monkeypatch.setenv("DOCVIEWER_AI_MODEL", "test")

    def request(self, path, payload):
        ref = "team/backend/main.py:1"
        answer = {
            "summary": "Проверка",
            "sources": [ref],
            "connections": [
                {
                    "source": "service:backend",
                    "target": dest,
                    "label": "Чтение",
                    "evidence": ref,
                }
                for dest in targets
            ],
        }
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    for revision, count in [(1, 50), (2, 2)]:
        selection = {
            "project": pid,
            "object_id": "service:backend",
            "revision": revision,
        }
        response = client.post("/api/analysis/preview", json=selection)
        assert response.status_code == 200, response.text
        draft = response.json()
        assert len(draft["report"]["connections"]) == (52 if revision == 1 else 2)
        response = client.post(
            "/api/analysis/apply",
            json={
                **selection,
                "token": draft["token"],
                "connections": list(range(count)),
            },
        )
        assert response.status_code == 200, response.text
    result = client.post("/api/projects/" + pid + "/rescan").json()
    assert len(service(result)["analysis"]["connections"]) == 52
    assert {e["target"] for e in result["edges"] if e["kind"] == "confirmed"} == set(
        targets
    )


def test_html_status_and_project_copy(workspace, monkeypatch):
    client, root = workspace
    pid = create(client, root)["id"]
    url = f"/api/projects/{pid}"
    page = root / "DocViewer.html"
    output = root / "docviewer-output" / "DocViewer.html"
    nested = root / "team/backend/DocViewer.html"

    def state():
        response = client.get(url + "/html")
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["path"] == str(page)
        return response.json()["state"]

    assert state() == "ready"
    assert nested.exists() and page.read_bytes() == output.read_bytes()
    assert (
        client.patch(
            "/api/services",
            json={
                "project": pid,
                "revision": 1,
                "service": "service:backend",
                "description": "Карточка обновлена",
            },
        ).status_code
        == 200
    )
    assert (
        "Карточка обновлена" in page.read_text()
        and "Карточка обновлена" in nested.read_text()
    )
    assert state() == "ready"
    (root / "team/backend/fresh.py").write_text("print(1)")
    assert state() == "stale"
    assert client.post(url + "/rescan?revision=1").status_code == 409
    assert client.post(url + "/rescan?revision=2").status_code == 200
    assert state() == "ready"
    yaml_file = root / "team/backend/docviewer-output/services/backend/service.yaml"
    data = yaml.safe_load(yaml_file.read_text())
    yaml_file.write_text(yaml.safe_dump({**data, "description": "Из файла"}))
    assert state() == "stale"
    assert client.post(url + "/rescan").status_code == 200
    assert "Из файла" in page.read_text()
    assert state() == "ready"
    for path in (page, output):
        path.unlink()
        assert state() == "missing"
        assert client.post(url + "/rescan").status_code == 200
        assert state() == "ready"
    monkeypatch.setattr("scanner.html_status.html_build", lambda: "new")
    assert state() == "stale"


def test_html_preserves_existing_files_and_rolls_back(workspace, monkeypatch):
    client, root = workspace
    page = root / "DocViewer.html"
    page.write_text("Мой документ")
    pid = create(client, root)["id"]
    url = f"/api/projects/{pid}"
    assert client.get(url + "/html").json()["state"] == "blocked"
    assert page.read_text() == "Мой документ"
    page.unlink()
    assert client.post(url + "/rescan").status_code == 200
    backup = [
        page,
        root / "team/backend/DocViewer.html",
        root / "docviewer-output/DocViewer.html",
    ]
    original = [p.read_bytes() for p in backup]
    (root / "team/backend/db.sql").write_text("CREATE TABLE new_data(id INT);")

    def fail(*args):
        raise ValueError("storage unavailable")

    with monkeypatch.context() as m:
        m.setattr(projects, "store_project", fail)
        assert client.post(url + "/rescan").status_code == 422
    assert [p.read_bytes() for p in backup] == original
    assert client.get(url + "/html").json()["state"] == "stale"
    page.write_text("Изменено вручную")
    assert client.post(url + "/rescan").status_code == 200
    assert page.read_text() == "Изменено вручную"
    assert client.get(url + "/html").json()["state"] == "blocked"
    page.unlink()
    page.symlink_to(root / "team/backend/db.sql")
    assert client.get(url + "/html").json()["state"] == "blocked"
    assert client.post(url + "/rescan").status_code == 200
    assert page.is_symlink() and "CREATE TABLE" in page.read_text()


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "filename",
    [
        "services/backend/README.md",
        "services/backend/database.puml",
        "service-notes.json",
        "viewer-import.zip",
        "services/backend/service.yaml",
        "unexpected.md",
    ],
)
def test_html_status_matches_protected_output_checks(workspace, nested, filename):
    client, root = workspace
    pid = create(client, root)["id"]
    url = f"/api/projects/{pid}"
    folder = root / "team/backend" if nested else root
    path = folder / "docviewer-output" / filename
    if filename.endswith("service.yaml"):
        spec = yaml.safe_load(path.read_text())
        spec["id"] = "not-allowed"
        path.write_text(yaml.safe_dump(spec))
    elif filename == "viewer-import.zip":
        path.unlink()
    else:
        if filename != "unexpected.md":
            assert path.is_file()
        path.write_text("manual edit")
    (root / "team/backend/new.py").write_text("print(1)")
    result = client.get(url + "/html")
    assert result.status_code == 200
    assert result.json()["state"] == "blocked"
    assert filename in result.json()["message"]
    assert client.post(url + "/rescan").status_code == 422
