import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import main, projects
from app.catalog import catalog, merge, unpack
from app.storage import metadata
from scanner import review
from scanner.__main__ import run
from scanner.discovery import stack_versions
from scanner.schema import schema


def test_stack_versions():
    versions = stack_versions(
        {
            Path("package.json"): json.dumps(
                {
                    "dependencies": {"react": "^18.3.1"},
                    "engines": {"node": ">=20"},
                }
            ),
            Path("requirements.txt"): "fastapi[standard]==0.115.0\n",
            Path("build.gradle"): "plugins { id 'org.springframework.boot' version '3.1.4' }\nsourceCompatibility = '17'",
            Path("pom.xml"): """<project><properties><java.version>21</java.version></properties></project>""",
            Path("pyproject.toml"): '[project]\nrequires-python = ">=3.12"',
        }
    )
    for expected in (
        "React ^18.3.1",
        "Node.js >=20",
        "FastAPI ==0.115.0",
        "Spring Boot 3.1.4",
        "Java 17",
        "Java 21",
        "Python >=3.12",
    ):
        assert expected in versions


def put(root, name, text):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(root))
    put(root, "orders/pom.xml", "<project><artifactId>orders</artifactId></project>")
    put(
        root,
        "orders/application.yml",
        """spring:
  application:
    name: orders
  datasource:
    url: jdbc:postgresql://admin:hunter223@db:5432/orders?password=hunter223
  kafka:
    bootstrap-servers: kafka:9092
  data:
    redis:
      host: cache
""",
    )
    put(
        root,
        "orders/Order.java",
        """@SpringBootApplication class Main {}
@FeignClient(name="payments")
interface Payment {
 @PostMapping("/pay") void pay();
}
class Orders {
 void create(){
  kafkaTemplate.send("order.created", msg);
  jdbcTemplate.query("select * from orders");
  redisTemplate.opsForValue().get("order");
 }
}""",
    )
    put(
        root,
        "orders/V1__tables.sql",
        """CREATE TABLE orders (id uuid primary key, title varchar(50),legacy TEXT);
CREATE TABLE line (id integer primary key, order_id uuid NOT NULL REFERENCES orders(id));""",
    )
    put(
        root,
        "orders/V10__migration.sql",
        "ALTER TABLE orders RENAME COLUMN total TO amount;",
    )
    put(
        root,
        "orders/V2__migration.sql",
        "ALTER TABLE orders ADD COLUMN total decimal(19,2);ALTER TABLE orders DROP COLUMN legacy;",
    )
    put(root, "payments/build.gradle.kts", "plugins {}")
    put(
        root,
        "payments/Pay.kt",
        """@SpringBootApplication class Payment
@PostMapping("/pay") fun pay() {}
@KafkaListener(topics = ["order.created"]) fun listen() {}""",
    )
    put(
        root,
        "payments/application.properties",
        "spring.kafka.bootstrap-servers=kafka:9092",
    )
    put(root, "analytics/requirements.txt", "fastapi")
    put(
        root,
        "analytics/main.py",
        """from fastapi import FastAPI
app=FastAPI()
@app.get("/reports")
def report():
    requests.get("http://orders:8080/orders?api_key=hunter223")
    session.execute("SELECT id FROM orders")
class User(BaseModel):
    id: str
""",
    )
    put(root, "analytics/.env.example", "DATABASE_URL=postgresql://db:5432/orders")
    put(root, "frontend/package.json", '{"name":"web"}')
    put(
        root,
        "frontend/index.js",
        'const app=express();\n// fetch("https://fake.com")\napp.get("/order",handler);fetch("http://orders/list")',
    )
    put(root, "api/package.json", '{"name":"api"}')
    put(
        root,
        "api/app.ts",
        'import { Controller } from "@nestjs/common";\n@Controller("api") class Demo { @Get("status") status() { axios.get("http://payments/pay") } }',
    )
    put(root, "django/requirements.txt", "django")
    put(
        root,
        "django/models.py",
        "class Order(models.Model):\n    title = models.CharField(max_length=100)",
    )
    put(root, "django/tests/test_x.py", 'requests.get("https://fake.com")')
    return root


def test_scan(repo, tmp_path):
    out = tmp_path / "output"
    args = [
        str(repo),
        "--output",
        str(out),
        "--incremental",
        "--no-ai",
        "--non-interactive",
    ]
    data = run(args)
    assert run(args) == data
    ids = {n["id"] for n in data["nodes"]}
    assert len([x for x in ids if x.startswith("service:")]) == 6
    assert "table:db-5432-orders:public:orders" in ids
    assert "table:analytics-db:public:analytics_user" not in ids
    table = next(
        n for n in data["nodes"] if n["name"] == "orders" and n["kind"] == "table"
    )
    assert [f["name"] for f in table["fields"]] == ["id", "title", "amount"]
    assert len([e for e in data["edges"] if e["kind"] == "er"]) == 1
    assert len([e for e in data["edges"] if e["kind"] == "call"]) == 4
    assert {e["kind"] for e in data["edges"]} >= {
        "access",
        "publish",
        "consume",
        "cache",
    }
    assert not any("fake.com" in uid for uid in ids)
    assert all(
        b"hunter223" not in p.read_bytes()
        for d in (out, tmp_path / "state")
        for p in d.rglob("*")
        if p.is_file()
    )
    bundle = (out / "viewer-import.zip").read_bytes()
    assert (
        catalog(merge({}, unpack([("bundle.zip", bundle)])))["edges"] == data["edges"]
    )
    assert 'id="snapshot"' in (out / "DocViewer.html").read_text()
    put(out, "services/web/README.md", "ручная правка")
    with pytest.raises(ValueError):
        run(args)


def test_web_project(repo, tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "registry.db"))
    metadata.create_all(engine)
    for module in (main, projects):
        monkeypatch.setattr(module, "engine", engine)
    with TestClient(main.app) as c:
        assert "orders" in c.get("/api/projects/folders").json()["children"]
        assert c.get("/api/projects/folders?path=..").status_code == 422
        r = c.post("/api/projects", json={"name": "Система", "folder": str(repo)})
        assert r.status_code == 200, r.text
        pid = r.json()["id"]
        assert len(c.get("/api/projects").json()) == 1
        assert c.get("/api/catalog").json()["revision"] == 0
        assert c.get("/api/export/zip?project=" + pid).content.startswith(b"PK")
        put(repo, "orders/V11__new.sql", "CREATE TABLE added (id INT);")
        url = "/api/projects/" + pid
        changed = c.post(url + "/rescan").json()
        assert changed["revision"] == 2 and any(
            n["name"] == "added" for n in changed["nodes"]
        )
        repo.rename(tmp_path / "moved")
        assert c.post(url + "/rescan").status_code == 422
        assert c.get(url).json()["revision"] == 2
    engine.dispose()


def test_models_and_decisions(repo, tmp_path, monkeypatch):
    put(repo, "analytics/main.py", 'requests.get(os.getenv("PAY_URL"))')
    out = tmp_path / "out"
    calls = []

    def mock(self, path, payload):
        calls.append(payload)
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"choice": "payments", "reason": "Тест"})
                    }
                }
            ]
        }

    monkeypatch.setattr(review.Review, "request", mock)
    monkeypatch.setattr(review.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        review,
        "choose",
        lambda p, o: (
            "Подтвердить предложение AI"
            if "Подтвердить предложение AI" in o
            else "Отклонить"
        ),
    )
    args = [str(repo), "--model", "test", "--output", str(out)]
    first = run(args)
    assert any(
        e["source"] == "service:analytics" and e["target"] == "service:payments"
        for e in first["edges"]
    )
    assert "hunter223" not in str(calls)
    calls.clear()
    assert run(args) == first
    assert not calls
    put(repo, "analytics/main.py", 'requests.get(os.getenv("OTHER_URL"))')
    run(args)
    assert calls


def test_migrations():
    warnings = []
    data = schema(
        {
            Path(
                "versions/start.py"
            ): "def upgrade():\n op.create_table('users', sa.Column('id', sa.Integer(), primary_key=True))",
            Path(
                "changelog.xml"
            ): '<databaseChangeLog><changeSet><createTable tableName="basket"><column name="id" type="INT"><constraints primaryKey="true"/></column></createTable></changeSet></databaseChangeLog>',
        },
        [],
        warnings,
        "public",
    )
    assert data.tables["public.users"]["id"]["keys"] == ["PK"]
    assert data.tables["public.basket"]["id"]["keys"] == ["PK"]


def test_offline_ai_failure_and_remote_guard(repo, tmp_path, monkeypatch):
    import httpx

    calls = []

    def broken(self, path, payload):
        calls.append(path)
        if len(calls) == 1:
            raise httpx.ReadTimeout("timeout")
        return {"choices": [{"message": {"content": "invalid json"}}]}

    monkeypatch.setattr(review.Review, "request", broken)
    out = tmp_path / "out"
    args = [str(repo), "--non-interactive", "--model", "test", "--output", str(out)]
    run(args + ["--base-url", "https://example.org/v1"])
    assert calls == []
    assert "отключена" in (out / "scan-report.md").read_text()
    run(args)
    assert len(calls) == 3
    assert "AI не ответил" in (out / "scan-report.md").read_text()
    assert (out / "viewer-import.zip").exists()


def test_rejected_then_reviewed(tmp_path, monkeypatch):
    from types import SimpleNamespace

    args = SimpleNamespace(
        profile="prod",
        non_interactive=False,
        review=False,
        no_ai=True,
        model=None,
        base_url=None,
    )
    monkeypatch.setattr(review.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(review, "choose", lambda p, o: "Отклонить")
    q = ("orders", "call", "PAY_URL", ["billing"], ["file:3"])
    assert review.Review(tmp_path, tmp_path, args, []).ask(*q) is None
    monkeypatch.setattr(review, "choose", lambda p, o: "Выбрать billing")
    assert review.Review(tmp_path, tmp_path, args, []).ask(*q) is None
    args.review = True
    assert review.Review(tmp_path, tmp_path, args, []).ask(*q) == "billing"


def test_profile_cache_and_queue(tmp_path, monkeypatch):
    root = tmp_path / "queue"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    put(root, "requirements.txt", "flask")
    put(
        root,
        "main.py",
        """app = Flask("demo")
@app.route("/customers")
def info():
    cache.set("order:123", value, timeout=300)
    channel.basic_publish(exchange="",routing_key="jobs")
""",
    )
    put(root, "application-prod.yml", "redis:\n  host: prod\nrabbitmq:\n  host: broker")
    put(root, "application-dev.yml", "redis:\n  host: dev")
    data = run(
        [
            str(root),
            "--profile",
            "prod",
            "--no-ai",
            "--non-interactive",
            "--output",
            str(tmp_path / "out"),
        ]
    )
    assert any(
        e.get("ttl") == 300 and e["target"] == "cache:redis-prod" for e in data["edges"]
    )
    assert any(e["target"] == "queue:rabbit-broker:jobs" for e in data["edges"])


def test_project_default_schema(repo, tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "schema.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(projects, "engine", engine)
    put(repo, "orders/V12__billing.sql", "CREATE TABLE billing.invoices (id int);")
    with TestClient(main.app) as c:
        body = {"name": "Sales", "folder": str(repo), "db_schema": "sales"}
        created = c.post("/api/projects", json=body)
        assert created.status_code == 200, created.text
        pid = created.json()["id"]
        assert c.get("/api/projects").json()[0]["db_schema"] == "sales"

        def schemas(response):
            return {
                n["name"]: n["schema"]
                for n in response.json()["nodes"]
                if n["kind"] == "table"
            }

        assert schemas(created)["orders"] == "sales"
        assert schemas(created)["invoices"] == "billing"
        path = "/api/projects/" + pid
        assert schemas(c.post(path + "/rescan"))["orders"] == "sales"
        body["db_schema"] = "warehouse"
        assert schemas(c.put(path, json=body))["orders"] == "warehouse"
        body["db_schema"] = "invalid value"
        assert c.put(path, json=body).status_code == 422
        assert schemas(c.get(path))["orders"] == "warehouse"
    engine.dispose()


@pytest.mark.parametrize(
    "file,code",
    [
        (
            "app.py",
            """class User(Base):
    __tablename__='users'
class Purchase(Base):
    __tablename__='orders'
    user = relationship("User", primaryjoin="Purchase.user_id == User.id")
""",
        ),
        (
            "models.py",
            """class User(models.Model):
    class Meta:
        db_table='users'
class Purchase(models.Model):
    user=models.ForeignKey(User, db_constraint=False, on_delete=models.CASCADE)
    class Meta:
        db_table='orders'
""",
        ),
        (
            "Models.java",
            """@Entity @Table(name="users") class User {}
@Entity @Table(name="orders") class Order {
@ManyToOne @JoinColumn(name="user_id",foreignKey=@ForeignKey(ConstraintMode.NO_CONSTRAINT))
private User user;
}""",
        ),
        (
            "Models.kt",
            """@Entity @Table(name="users") class User {}
@Entity @Table(name="orders") class Order {
@ManyToOne @JoinColumn(name="user_id")
val user: User
}""",
        ),
        (
            "models.ts",
            """@Entity('users') class User {}
@Entity('orders') class Purchase {
@ManyToOne(() => User, {createForeignKeyConstraints:false})
@JoinColumn({name: 'user_id'})
user!: User
}""",
        ),
        (
            "schema.prisma",
            """model User {
 id Int @id
 @@map("users")
}
model Order {
 user_id Int
 user User @relation(fields: [user_id], references: [id])
 @@map("orders")
}""",
        ),
    ],
)
def test_logical_orm_relation(file, code, tmp_path, monkeypatch):
    import io
    import zipfile

    from app.export import markdown

    root = tmp_path / "shop"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    put(root, file, code)
    sql = "CREATE TABLE users (id INT PRIMARY KEY); CREATE TABLE orders (id INT PRIMARY KEY, user_id INT"
    put(root, "schema.sql", sql + ");")
    out = tmp_path / "out"
    args = [str(root), "--output", str(out), "--no-ai", "--non-interactive"]
    result = run(args)
    links = [e for e in result["edges"] if e["kind"] == "er"]
    assert len(links) == 1 and links[0].get("relationType") == "orm"
    assert links[0]["label"] == "user_id"
    assert not any(
        "FK" in f["keys"] for n in result["nodes"] for f in n.get("fields", [])
    )
    assert "[ORM]" in next(out.rglob("*.puml")).read_text()
    with zipfile.ZipFile(io.BytesIO(markdown(result))) as md:
        assert any("ORM · user_id" in md.read(p).decode() for p in md.namelist())
    put(root, "schema.sql", sql + " REFERENCES users(id));")
    links = [e for e in run(args)["edges"] if e["kind"] == "er"]
    assert len(links) == 1 and not links[0].get("relationType")


def test_default_output_and_versioned_import(repo, tmp_path, monkeypatch):
    from zipfile import ZipFile

    import yaml

    root = repo / "orders"
    args = [str(root), "--no-ai", "--non-interactive"]
    first = run(args)
    out = root / "docviewer-output"
    assert first["schema_version"] == 2
    assert run(args) == first
    for filename in (
        "manifest.json",
        "architecture.json",
        "evidence.json",
        ".docviewer-scan",
    ):
        assert json.loads((out / filename).read_text())["schema_version"] == 2
    assert yaml.safe_load((out / "unresolved.yaml").read_text())["schema_version"] == 2
    assert "schema_version: 2" in (out / "scan-report.md").read_text()
    assert "docviewer-schema-version" in (out / "DocViewer.html").read_text()
    for item in (out / "services").rglob("*"):
        if item.is_file():
            assert "schema_version: 1" in item.read_text().splitlines()[:1] or "schema_version: 2" in item.read_text()
    with ZipFile(out / "viewer-import.zip") as archive:
        assert json.loads(archive.read("manifest.json"))["schema_version"] == 2
    engine = create_engine("sqlite:///" + str(tmp_path / "db"))
    metadata.create_all(engine)
    monkeypatch.setattr(main, "engine", engine)
    with TestClient(main.app) as c:
        r = c.post(
            "/api/import/v1/preview",
            files={
                "files": ("viewer-import.zip", (out / "viewer-import.zip").read_bytes())
            },
        )
        assert (
            c.post(
                "/api/import/v1/apply", json={"token": r.json()["token"]}
            ).status_code
            == 200
        )
        assert c.get("/api/catalog").json()["edges"] == first["edges"]
    engine.dispose()


def test_web_output_rollback_and_manual_edits(repo, tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "db"))
    metadata.create_all(engine)
    monkeypatch.setattr(projects, "engine", engine)
    with TestClient(main.app) as c:
        data = {"name": "Store", "folder": str(repo)}
        response = c.post("/api/projects", json=data).json()
        out = repo / "docviewer-output"
        snapshot = out / "architecture.json"
        old = snapshot.read_bytes()
        assert json.loads(old)["nodes"] == response["nodes"]
        put(repo, "orders/V11__new.sql", "CREATE TABLE added (id INT);")
        assert c.post("/api/projects", json=data).status_code == 409
        assert snapshot.read_bytes() == old
        url = "/api/projects/" + response["id"]
        assert c.post(url + "/rescan").status_code == 200
        assert json.loads(snapshot.read_text())["revision"] == 2
        edited = out / "services/orders/README.md"
        edited.write_text("Ручные изменения")
        assert c.post(url + "/rescan").status_code == 422
        assert c.get(url).json()["revision"] == 2
        assert edited.read_text() == "Ручные изменения"
    engine.dispose()
