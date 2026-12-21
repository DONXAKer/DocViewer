import io
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import main
from app.export import DIST, zipped
from app.plant import parse
from app.storage import metadata


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(main, "engine", engine)
    with TestClient(main.app, raise_server_exceptions=True) as c:
        yield c
    engine.dispose()


def preview(c, data, name="service.yaml", target=""):
    return c.post(
        "/api/import/preview", files={"files": (name, data)}, data={"target": target}
    )


def apply(c, response):
    assert response.status_code == 200, response.text
    return c.post("/api/import/apply", json={"token": response.json()["token"]})


def seed(c):
    data = c.get("/api/examples/demo").content
    assert apply(c, preview(c, data, "demo.zip")).json() == {"revision": 1}
    return data


def test_import_and_walk(client):
    c = client
    data = seed(c)
    model = c.get("/api/catalog").json()
    assert len(model["nodes"]) == 14
    assert not model["warnings"]
    assert preview(c, data, "demo.zip").json()["token"] is None
    assert len(c.get("/api/history").json()) == 1
    er = c.get("/api/er?db=db:orders-db").json()
    assert len(er["tables"]) == 3
    assert len([e for e in er["edges"] if e["kind"] == "er"]) == 2
    table = "table:orders-db:public:orders"
    graph = c.get(
        "/api/graph", params={"root": table, "depth": 1, "direction": "in"}
    ).json()
    assert graph["distances"] == {table: 0, "service:orders": 1, "service:analytics": 1}
    assert "service:payments" in graph["cycles"][0]
    assert c.get("/api/graph?root=service:orders&depth=20").status_code == 200
    assert any(n["id"] == table for n in c.get("/api/search?q=total_amount").json())


def test_immutable_versions_and_replacement(client):
    c = client
    seed(c)
    a = preview(c, "id: orders\ndependencies: [{service: missing}]")
    b = preview(c, "id: payments")
    assert len(a.json()["warnings"]) == 2
    assert apply(c, a).status_code == 200
    assert apply(c, b).status_code == 409
    assert apply(c, a).status_code == 409
    latest = c.get("/api/catalog").json()
    assert latest["revision"] == 2
    assert any(
        e["source"] == "service:checkout" and e["target"] == "service:orders"
        for e in latest["edges"]
    )
    assert any(n["id"] == "service:missing" and n["missing"] for n in latest["nodes"])
    assert not c.get("/api/catalog?revision=1").json()["warnings"]


def test_attachments_and_errors(client):
    c = client
    seed(c)
    assert apply(c, preview(c, "# New title", "README.md", "orders")).status_code == 200
    assert c.get("/api/search?q=New%20title").json()[0]["id"] == "service:orders"
    bad = preview(c, "@startuml\n!include hello\n@enduml", "database.puml", "orders")
    assert bad.status_code == 422 and "database.puml:2" in bad.text
    assert preview(c, "id: foo\nbad: key").status_code == 422
    assert preview(c, "id: foo\nid: bar").status_code == 422
    assert preview(c, zipped({"../a.yaml": "id: abc"}), "f.zip").status_code == 422
    assert c.get("/api/catalog").json()["revision"] == 2
    puml = "@startuml\nentity orders {\n* id : UUID\n}\n@enduml"
    assert apply(c, preview(c, puml, "database.puml", "orders")).status_code == 200
    assert parse(puml, "file")[0]["orders"][0] == {
        "name": "id",
        "type": "UUID",
        "mandatory": True,
        "keys": [],
    }


def test_exports(client):
    c = client
    seed(c)
    partial = c.get("/api/export/json?service=service:orders").json()
    ids = {n["id"] for n in partial["nodes"]}
    assert "service:payments" in ids and "external:bank-api" not in ids
    assert all({e["source"], e["target"]} <= ids for e in partial["edges"])
    with zipfile.ZipFile(io.BytesIO(c.get("/api/export/markdown").content)) as z:
        pages = [z.read(p).decode() for p in z.namelist()]
        assert any("erDiagram" in page and "||--|{" in page for page in pages)
        assert all(
            path in z.namelist()
            for page in pages
            for path in re.findall(r"\]\((N\d+\.md)\)", page)
        )
    assert (
        apply(
            c, preview(c, 'id: evil\nname: "</script><script>1</script>"')
        ).status_code
        == 200
    )
    if (DIST / "app.js").exists():
        page = c.get("/api/export/html").text
        assert 'src="/app.js"' not in page and 'href="/index.css"' not in page
        assert "<script>1</script>" not in page and 'id="snapshot"' in page
        assert "<style>" in page and len(page) > 100000


def test_template_and_transaction(client):
    c = client
    assert (
        apply(
            c, preview(c, c.get("/api/examples/template").content, "template.zip")
        ).status_code
        == 200
    )
    invalid = zipped(
        {
            "one/service.yaml": "id: first",
            "two/service.yaml": "id: second\ndatabases: [{id: foo, diagram: absent.puml}]",
        }
    )
    assert preview(c, invalid, "broken.zip").status_code == 422
    assert [
        n["id"] for n in c.get("/api/catalog").json()["nodes"] if n["kind"] == "service"
    ] == ["service:my-service"]
    assert preview(c, "id: my-service\ntechnology: {version: .inf}").status_code == 422
    assert preview(c, b"\xff").status_code == 422
    assert (
        c.get(
            "/api/export/markdown?service=table:catalog-db:public:products"
        ).status_code
        == 404
    )


def test_importer_v1_versions_and_legacy(client):
    c = client
    assert (
        c.get("/api/import/v1/schema").json()["properties"]["schema_version"]["const"]
        == 1
    )
    for value in ("2", "true", "1.0", '"1"', "null"):
        error = preview(c, f"schema_version: {value}\nid: abc")
        assert error.status_code == 422 and "schema_version" in error.text
    for path, bad in [
        ("manifest.json", '{"format":"docviewer","schema_version":2}'),
        ("README.md", "<!-- schema_version: 2 -->"),
        ("data.puml", "' schema_version: 2\n@startuml\n@enduml"),
    ]:
        result = preview(c, zipped({"service.yaml": "id: abc", path: bad}), "in.zip")
        assert result.status_code == 422 and path in result.text
    assert c.get("/api/catalog").json()["revision"] == 0
    assert apply(c, preview(c, "id: legacy")).status_code == 200
    files = [
        ("files", ("manifest.json", '{"format":"docviewer","schema_version":1}')),
        ("files", ("first/service.yaml", "schema_version: 1\nid: first")),
        ("files", ("second/service.yaml", "schema_version: 1\nid: second")),
    ]
    result = c.post("/api/import/v1/preview", files=files)
    assert result.json()["schema_version"] == 1
    assert (
        c.post(
            "/api/import/v1/apply", json={"token": result.json()["token"]}
        ).status_code
        == 200
    )
    model = c.get("/api/catalog").json()
    assert model["schema_version"] == 1 and model["revision"] == 2
    assert len(model["nodes"]) == 3
    assert c.get("/api/export/json?service=service:first").json()["schema_version"] == 1


def test_service_edits_create_catalog_revision(client):
    seed(client)
    payload = {
        "service": "service:orders",
        "revision": 1,
        "description": "Принимает заказ",
        "domain": "Покупки",
        "others": ["service:payments"],
    }
    updated = client.patch("/api/services", json=payload)
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2
    assert client.patch("/api/services", json=payload).status_code == 409
    assert len(client.get("/api/search?q=Покупки").json()) == 2
    assert "Покупки" not in client.get("/api/catalog?revision=1").text
    assert "Принимает заказ" in client.get("/api/history").text


def test_merge_catalog_objects(client):
    seed(client)
    url = "/api/objects/merge"
    payload = {"revision": 1, "source": "external:bank-api", "target": "service:orders"}
    assert (
        client.post(url, json={**payload, "target": "db:orders-db"}).status_code == 422
    )
    response = client.post(url, json=payload)
    assert response.status_code == 200, response.text
    model = response.json()
    assert any(
        e["target"] == "service:orders" and e.get("endpoint") == "POST /charge"
        for e in model["edges"]
    )
    assert not any(n["id"] == "external:bank-api" for n in model["nodes"])
    assert client.get("/api/catalog").json() == model
    assert (
        client.post(url, json={**payload, "revision": 2, "undo": True}).status_code
        == 200
    )
    assert len(client.get("/api/history").json()) == 3


def test_merge_databases_and_tables(client):
    apply(
        client,
        preview(
            client,
            """id: accounts
databases:
  - id: copy
    tables: [{name: invoices, access: [read]}]
  - id: main
    tables: [{name: invoices, access: [read]}, {name: orders, access: [write]}]
""",
        ),
    )
    response = client.post(
        "/api/objects/merge",
        json={"revision": 1, "source": "db:copy", "target": "db:main"},
    )
    assert response.status_code == 200, response.text
    model = response.json()
    assert all(n.get("db", "db:main") == "db:main" for n in model["nodes"])
    assert len([e for e in model["edges"] if e["kind"] == "access"]) == 2


def test_defer_merge_when_primary_is_only_a_reference(client):
    data = """id: front
dependencies: [{service: api}]
object_merges: [{duplicate: 'service:front', primary: 'service:api'}]
"""
    assert apply(client, preview(client, data)).status_code == 200
    model = client.get("/api/catalog").json()
    assert len(model["nodes"]) == 2
    assert any("Объединение отложено" in message for message in model["warnings"])
    assert apply(client, preview(client, "id: api")).status_code == 200
    model = client.get("/api/catalog").json()
    assert len(model["nodes"]) == 1
    assert model["nodes"][0]["aliases"] == ["service:front"]


def test_merge_table_definitions_and_restore(client):
    seed(client)
    url = "/api/objects/merge"
    source = "table:orders-db:public:order_items"
    target = "table:orders-db:public:orders"
    original = client.get("/api/catalog").json()
    payload = {"revision": 1, "source": source, "target": target}
    merged = client.post(url, json=payload).json()
    table = next(n for n in merged["nodes"] if n["id"] == target)
    assert table["aliases"] == [source]
    assert len(table["definitions"]) == 2
    assert all(source not in (e["source"], e["target"]) for e in merged["edges"])
    result = client.post(url, json={**payload, "revision": 2, "undo": True}).json()
    assert result == {**original, "revision": 3}
