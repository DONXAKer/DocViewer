import io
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
