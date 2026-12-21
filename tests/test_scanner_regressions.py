import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scanner.__main__ import run
from scanner.code import extract
from scanner.output import publish
from scanner.schema import schema


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "Проект с пробелами"
    root.mkdir()
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    return root


def scan(project):
    return run([str(project), "--incremental", "--non-interactive", "--no-ai"])


def test_other_process_cannot_replace_output_during_rollback(project):
    out = project / "docviewer-output"
    (project / "schema.sql").write_text("CREATE TABLE old (id INT);")
    scan(project)
    original = (out / "architecture.json").read_bytes()
    (project / "schema.sql").write_text("CREATE TABLE updated (id INT);")
    cmd = [
        sys.executable,
        "-m",
        "scanner",
        str(project),
        "--non-interactive",
        "--no-ai",
    ]
    env = dict(os.environ, PYTHONUTF8="1")
    review = SimpleNamespace(pending=[], reused=0)
    with (
        pytest.raises(RuntimeError, match="rollback"),
        publish(out, {"a/service.yaml": "id: a\n"}, [], review, [], project),
    ):
        blocked = subprocess.run(
            cmd, check=False, capture_output=True, timeout=20, env=env
        )
        assert blocked.returncode != 0
        assert "другое сканирование" in blocked.stderr.decode()
        # A writer that already passed preflight must also fail at publication.
        with (
            pytest.raises(ValueError, match="другое сканирование"),
            publish(out, {"b/service.yaml": "id: b\n"}, [], review, [], project),
        ):
            pytest.fail("A concurrent writer entered the publication transaction")
        assert (out / "services/a/service.yaml").exists()
        raise RuntimeError("rollback")
    assert (out / "architecture.json").read_bytes() == original
    subprocess.run(cmd, check=True, timeout=20, env=env)
    result = json.loads((out / "architecture.json").read_text(encoding="utf-8"))
    assert any(n["name"] == "updated" for n in result["nodes"])


@pytest.mark.parametrize(
    "file,code",
    [
        ("app.py", 'requests.get(f"http://{HOST}/users/{ID}")'),
        ("app.py", """requests.get(f"http://{os.getenv('HOST')}/users/{ID}")"""),
        ("app.ts", "fetch(`http://${process.env.HOST}/users/${ID}`)"),
        ("app.js", "axios.get(`http://${HOST}/users/${ID}`)"),
    ],
)
def test_url_templates(project, file, code):
    (project / file).write_text(code)
    (project / ".env.example").write_text("HOST=payments\nID=42")
    (project / "payments").mkdir()
    (project / "payments/requirements.txt").touch()
    (project / "payments/main.py").write_text("app=FastAPI()")
    (project / "Dockerfile").touch()
    model = scan(project)
    assert scan(project) == model
    calls = [e for e in model["edges"] if e["kind"] == "call"]
    assert len(calls) == 1
    assert calls[0]["target"] == "service:payments"
    assert "/users/42" in str(calls[0])


@pytest.mark.parametrize(
    "column,relationship",
    [
        ("Column", ""),
        ("mapped_column", 'user = relationship("User", foreign_keys=[user_id])'),
    ],
)
def test_sqlalchemy_constraints_over_ddl(project, column, relationship):
    (project / "models.py").write_text(f"""
class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
class Order(Base):
    __tablename__ = "orders"
    user_id = {column}(Integer, ForeignKey("users.id"))
    {relationship}
""")
    ddl = "CREATE TABLE users (id INT PRIMARY KEY); CREATE TABLE orders (user_id INT"
    for constraint in (None, "", " REFERENCES users(id)"):
        if constraint is not None:
            (project / "schema.sql").write_text(ddl + constraint + ");")
        model = scan(project)
        links = [e for e in model["edges"] if e["kind"] == "er"]
        assert len(links) == 1
        assert links[0].get("relationType") == (None if constraint else "orm")
        assert links[0]["label"] == "user_id"
        field = next(
            f
            for n in model["nodes"]
            for f in n.get("fields", [])
            if f["name"] == "user_id"
        )
        assert ("FK" in field["keys"]) == bool(constraint)


@pytest.mark.parametrize(
    "file,source",
    [
        (
            "User.java",
            '@Entity public class User { @Id private Long id; @Column(name="email") private String mail; }',
        ),
        (
            "User.kt",
            '@Entity data class User(@Id val id: Long, @Column(name="email") val mail: String)',
        ),
    ],
)
def test_implicit_entity_fields(file, source):
    (item,) = extract(Path(file), source)
    assert item["name"] == "User"
    assert item["fields"]["id"]["keys"] == ["PK"]
    assert item["fields"]["email"]["type"] == "String"


@pytest.mark.parametrize(
    "header",
    [
        '@Entity(name="DomainUser") @Table(name="users")',
        '@Table(name="users") @Entity(name="DomainUser")',
    ],
)
def test_entity_name_does_not_duplicate_table(header):
    (item,) = extract(
        Path("User.java"), header + " public class User { @Id private Long id; }"
    )
    assert (item["model"], item["name"]) == ("User", "users")
    assert item["fields"]["id"]["keys"] == ["PK"]


def test_compose_variants_use_own_databases(project):
    (project / "compose.yaml").write_text("""
services:
  billing:
    build: .
    environment:
      DATABASE_URL: postgresql://db/bills
  reporting:
    build:
      context: .
    environment:
      - DATABASE_URL=postgresql://db/reports
""")
    (project / "application.properties").write_text("spring.application.name=common")
    (project / "schema.sql").write_text("CREATE TABLE sample (id int);")
    data = scan(project)
    assert scan(project) == data
    assert {
        (e["source"], e["target"]) for e in data["edges"] if e["kind"] == "database"
    } == {("service:billing", "db:db-bills"), ("service:reporting", "db:db-reports")}


@pytest.mark.parametrize("servers", ["[kafka:9092]", "[kafka:9092, backup:9092]"])
def test_kafka_yaml_broker_list(project, servers):
    (project / "application.yaml").write_text(
        "spring:\n  kafka:\n    bootstrap-servers: " + servers
    )
    (project / "Events.java").write_text(
        'kafkaTemplate.send("created", msg); @KafkaListener(topics="created")'
    )
    data = scan(project)
    assert {e["kind"] for e in data["edges"]} >= {"publish", "consume"}
    topics = [n["id"] for n in data["nodes"] if n["kind"] == "topic"]
    assert len(topics) == 1 and "kafka-9092" in topics[0]
    (project / "application.yaml").write_text(
        "spring.kafka.bootstrap-servers: " + ",".join(reversed(yaml.safe_load(servers)))
    )
    assert scan(project)["edges"] == data["edges"]


def test_search_path_is_sequential_and_scoped():
    warnings = []
    data = schema(
        {
            Path("V1.sql"): """
            SET search_path TO sales, public;
            CREATE TABLE users (id INT PRIMARY KEY);
            CREATE TABLE orders (user_id INT REFERENCES users(id));
            SET search_path = billing, sales;
            CREATE TABLE invoices (user_id INT REFERENCES users(id));
            BEGIN;
            SET LOCAL search_path TO "tmp";
            CREATE TABLE scratch (id INT);
            COMMIT;
            CREATE TABLE items (id INT);
            RESET search_path;
            CREATE TABLE restored (id INT);
            SET search_path = sales;
        """,
            Path("V2.sql"): "CREATE TABLE other (id INT);",
        },
        [],
        warnings,
        "custom",
    )
    assert not warnings
    assert data.refs == {
        ("sales.orders", "user_id"): "sales.users",
        ("billing.invoices", "user_id"): "sales.users",
    }
    assert set(data.tables) == {
        "sales.users",
        "sales.orders",
        "billing.invoices",
        "tmp.scratch",
        "billing.items",
        "custom.restored",
        "custom.other",
    }
    assert data.default == "custom"


def test_dynamic_search_path_is_not_silently_public():
    warnings = []
    data = schema(
        {
            Path(
                "schema.sql"
            ): 'SET search_path = "$user", public; CREATE TABLE x (id INT); CREATE TABLE sales.y (id INT);'
        },
        [],
        warnings,
        "public",
    )
    assert set(data.tables) == {"sales.y"}
    assert any("search_path" in w for w in warnings)


def test_fallback_preserves_qualified_sql_types(monkeypatch):
    monkeypatch.setattr("scanner.schema.sqlglot", None)
    warnings = []
    data = schema(
        {
            Path("V1.sql"): """
    CREATE TABLE events (
        created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
        updated_at TIMESTAMP(6) WITHOUT TIME ZONE,
        amount DOUBLE PRECISION CHECK (amount > 0),
        tag CHARACTER VARYING(60) UNIQUE,
        user_id BIGINT REFERENCES users(id)
    );
    ALTER TABLE events ADD COLUMN price DECIMAL(19, 2) DEFAULT 0;
    """
        },
        [],
        warnings,
        "public",
    )
    cols = data.tables["public.events"]
    assert {k: v["type"] for k, v in cols.items()} == {
        "created_at": "TIMESTAMP WITH TIME ZONE",
        "updated_at": "TIMESTAMP(6) WITHOUT TIME ZONE",
        "amount": "DOUBLE PRECISION",
        "tag": "CHARACTER VARYING(60)",
        "user_id": "BIGINT",
        "price": "DECIMAL(19, 2)",
    }
    assert cols["created_at"]["mandatory"]
    assert cols["tag"]["keys"] == ["UK"]
    assert cols["user_id"]["keys"] == ["FK"]
