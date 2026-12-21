import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import main, projects
from app.catalog import catalog, merge, unpack
from app.export import markdown
from app.storage import metadata
from scanner.__main__ import run


@pytest.fixture
def shared(tmp_path, monkeypatch):
    root = tmp_path / "shop"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(root))
    for app in ("api", "warehouse"):
        folder = root / app
        folder.mkdir(parents=True)
        (folder / "Dockerfile").touch()
        (folder / ".env.example").write_text("DATABASE_URL=postgresql://db/shop")
    (root / "api/Order.java").write_text("""
@Entity @Table(name="orders")
class Order {
    @Id Long id;
    @Column String title;
    @Column String extra;
}
""")
    (root / "warehouse/V1.sql").write_text("""
CREATE TABLE orders (id INT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE line (order_id INT REFERENCES orders(id));
""")
    return root


def test_common_table_export_and_reimport(shared, tmp_path):
    result = run([str(shared), "--no-ai", "--non-interactive"])
    out = shared / "docviewer-output"
    tables = [t for t in result["nodes"] if t.get("name") == "orders"]
    assert len(tables) == 1
    table = tables[0]
    assert [(f["name"], f["type"]) for f in table["fields"]] == [
        ("id", "INT"),
        ("title", "TEXT"),
        ("extra", "String"),
    ]
    assert table["fields"][1]["mandatory"]
    assert [d["origin"] for d in table["definitions"]] == ["migration", "orm"]
    assert table["definitions"][1]["source"].endswith("Order.java:2")
    differences = {d["name"]: d for d in table["differences"]}
    assert differences["title"]["conflicting"]
    assert [v["mandatory"] for v in differences["title"]["values"]] == [True, False]
    assert not differences["extra"]["conflicting"]
    assert differences["extra"]["values"][0]["definition"] == 1
    assert len([e for e in result["edges"] if e["kind"] == "er"]) == 1
    assert any("Расхождения схем" in w for w in result["warnings"])
    archive = (out / "viewer-import.zip").read_bytes()
    restored = catalog(merge({}, unpack([("input.zip", archive)])))
    assert restored["nodes"] == result["nodes"]
    assert restored["edges"] == result["edges"]
    for file in ("scan-report.md", "DocViewer.html", "architecture.json"):
        text = (out / file).read_text(encoding="utf-8")
        assert "V1.sql" in text and "Order.java" in text
    with zipfile.ZipFile(io.BytesIO(markdown(result))) as md:
        assert any(
            b"Order.java" in md.read(p) and b"V1.sql" in md.read(p)
            for p in md.namelist()
        )
    log = (tmp_path / "state/logs/scans.log").read_text(encoding="utf-8")
    assert "cli shop" in log and "Расхождения" in log and "Готово" in log


def test_physical_fk_replaces_equivalent_orm_link_from_another_service(shared):
    (shared / "api/Line.java").write_text("""
@Entity @Table(name="line")
class Line {
    @ManyToOne @JoinColumn(name="order_id") private Order order;
}
""")
    result = run([str(shared), "--no-ai", "--non-interactive"])
    links = [e for e in result["edges"] if e["kind"] == "er"]
    assert len(links) == 1 and not links[0].get("relationType")
    assert "[ORM] order_id" in (
        shared / "docviewer-output/services/api/database.puml"
    ).read_text(encoding="utf-8")


def test_legacy_descriptions_are_order_independent():
    def service(name, fields, ns="public"):
        return {
            "service.yaml": f"id: {name}\ndatabases: [{{id: shop, schema: {ns}, diagram: tables.puml}}]",
            "tables.puml": "@startuml\nentity orders {\n" + fields + "\n}\n@enduml",
        }

    first = service("first", "* id : INT <<PK>>\ntitle : TEXT")
    same = service("same", "title : TEXT\n* id : INT <<PK>>")
    assert catalog({"first": first, "same": same})["warnings"] == []
    other = service("other", "* title : TEXT")
    another = service("another", "title : INT", "other")
    docs = {"other": other, "another": another, "first": first}
    result = catalog(docs)
    assert result == catalog(dict(reversed(list(docs.items()))))
    assert len(result["warnings"]) == 1
    (table,) = [n for n in result["nodes"] if n.get("differences")]
    assert table["schema"] == "public"
    assert table["definitions"][0]["source"] == "first/tables.puml"
    assert table["definitions"][1]["origin"] == "diagram"


def test_web_rescan_clears_differences_and_logs_failure(shared, tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "registry.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(projects, "engine", engine)
    with TestClient(main.app) as c:
        response = c.post("/api/projects", json={"folder": str(shared), "name": "Shop"})
        assert response.status_code == 200
        assert any(n.get("differences") for n in response.json()["nodes"])
        url = "/api/projects/" + response.json()["id"]
        (shared / "api/Order.java").unlink()
        updated = c.post(url + "/rescan")
        assert updated.status_code == 200
        assert not any(n.get("differences") for n in updated.json()["nodes"])
        path = shared / "docviewer-output/scan-report.md"
        path.write_text("manual edit with confidential data")
        assert c.post(url + "/rescan").status_code == 422
        assert c.get(url).json()["revision"] == 2
        log = (tmp_path / "state/logs/scans.log").read_text(encoding="utf-8")
        assert "web shop" in log and "Ошибка" in log and "изменены вручную" in log
        assert "confidential data" not in log
    engine.dispose()


def test_schema_decision_round_trip(shared, tmp_path, monkeypatch):
    from app import service_editor
    from scanner.review import AI

    class Fake:
        config = AI()
        active = True
        choice = 2

        def request(self, path, payload):
            context = payload["messages"][1]["content"]
            assert "Order.java" not in context and "ручная заметка" not in context
            assert "TEXT" in context and "String" in context
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"choice": self.choice, "reason": "Вариант ORM"}
                            )
                        }
                    }
                ]
            }

    fake = Fake()
    monkeypatch.setattr(service_editor, "ModelClient", lambda *_: fake)
    engine = create_engine("sqlite:///" + str(tmp_path / "schema.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(projects, "engine", engine)

    def table(data):
        return next(n for n in data["nodes"] if n.get("name") == "orders")

    def title(data):
        return next(f for f in table(data)["fields"] if f["name"] == "title")

    with TestClient(main.app) as c:
        data = c.post(
            "/api/projects", json={"folder": str(shared), "name": "Shop"}
        ).json()
        url = "/api/projects/" + data["id"]
        body = {
            "project": data["id"],
            "revision": 1,
            "table": table(data)["id"],
            "field": "title",
        }
        comment = c.patch("/api/schema", json={**body, "note": "ручная заметка"})
        assert comment.status_code == 200, comment.text
        assert title(comment.json()) == title(data)
        assert c.patch("/api/schema", json=body).status_code == 409
        body["revision"] = 2
        proposal = c.post("/api/schema/suggest", json=body)
        assert proposal.json() == {"choice": 2, "reason": "Вариант ORM"}
        fake.choice = 3
        assert c.post("/api/schema/suggest", json=body).status_code == 502
        assert c.get(url).json()["revision"] == 2
        assert (
            c.patch("/api/schema", json={**body, "field": "unknown"}).status_code == 422
        )
        column = {"type": "VARCHAR(80)", "keys": ["UK"], "mandatory": False}
        saved = c.patch(
            "/api/schema", json={**body, "column": column, "note": "ручная заметка"}
        )
        assert saved.status_code == 200, saved.text
        out = shared / "docviewer-output"
        assert "ручная заметка" in (out / "scan-report.md").read_text()
        restored = catalog(
            merge(
                {},
                unpack(
                    [("viewer-import.zip", (out / "viewer-import.zip").read_bytes())]
                ),
            )
        )
        refreshed = c.post(url + "/rescan").json()
        for result in (saved.json(), restored, refreshed):
            assert title(result) == dict(column, name="title")
            assert result["schema_decisions"][0]["note"] == "ручная заметка"
        sql = shared / "warehouse/V1.sql"
        sql.write_text(sql.read_text().replace("TEXT", "CHAR(15)"))
        changed = c.post(url + "/rescan").json()
        assert title(changed)["type"] == "CHAR(15)"
        diff = next(d for d in table(changed)["differences"] if d["name"] == "title")
        assert diff["stale"] and diff["decision"]["note"] == "ручная заметка"
        reset = c.patch("/api/schema", json={**body, "revision": changed["revision"]})
        assert reset.status_code == 200 and "schema_decisions" not in reset.json()


def test_same_service_conflict_survives_export(shared):
    (shared / "warehouse/V1.sql").rename(shared / "api/V1.sql")
    (shared / "api/V1.sql").write_text(
        "CREATE TABLE orders (id INT PRIMARY KEY, title TEXT NOT NULL, extra TEXT);"
    )
    data = run([str(shared), "--no-ai", "--non-interactive"])
    archive = (shared / "docviewer-output/viewer-import.zip").read_bytes()
    restored = catalog(merge({}, unpack([("input.zip", archive)])))
    for model in (data, restored):
        (table,) = [n for n in model["nodes"] if n["name"] == "orders"]
        assert [(d["service"], d["origin"]) for d in table["definitions"]] == [
            ("api", "migration"),
            ("api", "orm"),
        ]
        title = next(d for d in table["differences"] if d["name"] == "title")
        assert [(v["type"].upper(), v["mandatory"]) for v in title["values"]] == [
            ("TEXT", True),
            ("STRING", False),
        ]
        assert any("Расхождения схем" in w for w in model["warnings"])


def test_decision_follows_database_and_table_merges():
    from app.object_merge import write_rules
    from app.schema_choices import Change, change, write_decisions

    def snapshot(files):
        return catalog(
            merge({}, unpack([(name, text.encode()) for name, text in files.items()]))
        )

    files = {}
    for sid, db, table, dtype in [
        ("a", "first", "rows", "INT"),
        ("b", "first", "rows", "TEXT"),
        ("c", "second", "other", "BIGINT"),
    ]:
        files[f"{sid}/service.yaml"] = (
            f"id: {sid}\ndatabases: [{{id: {db}, diagram: tables.puml}}]"
        )
        files[f"{sid}/tables.puml"] = (
            f"@startuml\nentity {table} {{\nid : {dtype}\n}}\n@enduml"
        )
    uid = "table:first:public:rows"
    decision = Change(
        revision=1,
        table=uid,
        field="id",
        note="Ручная правка",
        column={"type": "CUSTOM", "keys": ["UK"], "mandatory": True},
    )
    files = write_decisions(files, change(snapshot(files), decision))
    moved = "table:second:public:rows"
    target = "table:second:public:other"
    rules = [["db:first", "db:second"]]
    model = snapshot(write_rules(files, rules))
    row = next(n for n in model["nodes"] if n["id"] == moved)
    assert row["fields"][0]["type"] == "CUSTOM"
    assert row["differences"][0]["decision"]["note"] == "Ручная правка"
    model = snapshot(write_rules(files, [*rules, [moved, target]]))
    row = next(n for n in model["nodes"] if n["id"] == target)
    assert row["differences"][0]["stale"]
    assert row["differences"][0]["decision"]["column"]["type"] == "CUSTOM"
    assert change(model, Change(revision=2, table=target, field="id")) == []
    assert snapshot(files)["schema_decisions"][0]["table"] == uid
