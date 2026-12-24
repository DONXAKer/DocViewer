import io
import zipfile
from pathlib import Path

import pytest
import yaml

from app.catalog import catalog, merge, read_service, unpack
from app.export import import_archive
from app.internals import aggregate, edge_key, trace
from scanner.__main__ import run
from scanner.internals import build_internals, merge_manual


def service_with_internals():
    return """schema_version: 2
id: orders
databases:
  - id: orders-db
    tables: [{name: orders, access: [read, write]}]
internals:
  domains: [{id: checkout, name: Оформление}]
  modules: [{id: orders, name: Заказы, domain: checkout}]
  inputs: [{id: create, kind: http, endpoint: POST /orders}]
  operations:
    - {id: handler, module: orders, name: create, symbol: orders.create}
  outputs:
    - {id: table, kind: database, database: orders-db, table: orders}
  edges:
    - {from: create, to: handler, type: handles, evidence: ['src/orders.py:2']}
    - {from: handler, to: table, type: writes, evidence: ['src/orders.py:3']}
"""


def test_v2_round_trip_and_v1_export():
    docs = merge({}, unpack([("service.yaml", service_with_internals().encode())]))
    model = catalog(docs)
    service = model["nodes"][0]
    assert model["schema_version"] == 2
    assert service["internals"]["internals_version"] == 1
    assert service["domain"] == ""
    assert catalog(merge({}, unpack([("x.zip", import_archive(docs["orders"]))])))[
        "nodes"
    ] == model["nodes"]
    archive = import_archive(docs["orders"], 1)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        assert yaml.safe_load(bundle.read("manifest.json"))["schema_version"] == 1
        exported = yaml.safe_load(bundle.read("service.yaml"))
    assert "internals" not in exported
    assert exported["schema_version"] == 1


@pytest.mark.parametrize(
    "original, replacement, message",
    [
        ("id: handler, module: orders, name: create", "id: create, module: orders, name: create", "Повторяющийся ID"),
        ("to: table, type: writes", "to: missing, type: writes", "Неизвестная цель"),
        ("to: handler, type: handles", "to: missing, type: handles", "Неизвестная цель"),
    ],
)
def test_v2_rejects_bad_references(original, replacement, message):
    source = service_with_internals().replace(original, replacement)
    with pytest.raises(ValueError, match=message):
        read_service(source, "service.yaml")


def test_trace_impact_filters_and_cycles():
    service = read_service(service_with_internals(), "service.yaml")
    internals = service.internals
    result = trace(internals, "table", direction="in")
    assert result["paths"][0]["nodes"] == ["table", "handler", "create"]
    assert result["paths"][0]["complete"]
    assert not trace(internals, "table", direction="in", access="read")["paths"]
    internals.edges.append(
        type(internals.edges[0]).model_validate(
            {"from": "handler", "to": "handler", "type": "calls"}
        )
    )
    cycled = trace(internals, "create")
    assert any(path["cycle"] for path in cycled["paths"])
    grouped = aggregate(internals)
    assert grouped["modules"][0]["id"] == "orders"


def test_python_end_to_end_paths(tmp_path, monkeypatch):
    root = tmp_path / "orders"
    root.mkdir()
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    (root / "requirements.txt").write_text("fastapi")
    (root / "application.yml").write_text(
        "spring:\n  kafka:\n    bootstrap-servers: kafka:9092\n"
    )
    (root / "schema.sql").write_text("CREATE TABLE orders(id INT);")
    (root / "app.py").write_text(
        """app = FastAPI()
@app.post('/orders')
def create_order():
    publish_created()
    return save_order()
@app.post('/paid')
def payment_completed():
    return save_order()
@app.get('/orders')
def list_orders():
    session.execute('SELECT * FROM orders')
def save_order():
    session.execute('INSERT INTO orders VALUES (1)')
def publish_created():
    producer.send('order.created', {})
"""
    )
    model = run([str(root), "--no-ai", "--non-interactive"])
    internals = next(n for n in model["nodes"] if n["kind"] == "service")["internals"]
    service = read_service(
        yaml.safe_dump({"schema_version": 2, "id": "x", "internals": internals}),
        "x",
    )
    internals = service.internals
    operations = {op.symbol.rsplit(".", 1)[-1]: op.id for op in internals.operations}
    assert operations.keys() >= {"create_order", "payment_completed", "list_orders", "save_order", "publish_created"}
    topic = next(out.id for out in internals.outputs if out.kind == "topic")
    impacted = trace(internals, topic, direction="in")
    starts = {path["nodes"][0] for path in impacted["paths"]}
    assert starts == {topic}
    completed_inputs = {
        path["nodes"][-1]
        for path in impacted["paths"]
        if path["complete"]
    }
    create_input = next(i.id for i in internals.inputs if i.endpoint == "POST /orders")
    assert completed_inputs == {create_input}
    table = next(out.id for out in internals.outputs if out.kind == "database")
    writers = trace(internals, table, direction="in", access="write")
    assert {
        internals_node
        for path in writers["paths"]
        if path["complete"]
        for internals_node in [path["nodes"][-1]]
    } == {create_input, next(i.id for i in internals.inputs if i.endpoint == "POST /paid")}
    readers = trace(internals, table, direction="in", access="read")
    assert any(
        path["nodes"][-1] == next(i.id for i in internals.inputs if i.endpoint == "GET /orders")
        for path in readers["paths"]
    )


def test_openapi_and_asyncapi_descriptions(tmp_path, monkeypatch):
    root = tmp_path / "contracts"
    root.mkdir()
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    (root / "requirements.txt").write_text("fastapi")
    (root / "openapi.yaml").write_text("""openapi: 3.0.0
paths:
  /orders:
    post:
      summary: Создать заказ
      description: Сохраняет заказ и возвращает его идентификатор.
""")
    (root / "asyncapi.yaml").write_text("""asyncapi: 2.6.0
channels:
  order.created:
    publish:
      summary: Заказ создан
      description: Публикация для платёжного сервиса.
  payment.completed:
    subscribe:
      summary: Оплата получена
""")
    model = run([str(root), "--no-ai", "--non-interactive"])
    internals = next(node for node in model["nodes"] if node["kind"] == "service")["internals"]
    api = next(entry for entry in internals["inputs"] if entry.get("endpoint") == "POST /orders")
    published = next(entry for entry in internals["outputs"] if entry.get("topic") == "order.created")
    consumed = next(entry for entry in internals["inputs"] if entry.get("topic") == "payment.completed")
    assert api["description"] == "Создать заказ\nСохраняет заказ и возвращает его идентификатор."
    assert published["description"] == "Заказ создан\nПубликация для платёжного сервиса."
    assert consumed["description"] == "Оплата получена"


def test_modules_and_unresolved_overloads():
    group = {
        Path("src/main/java/com/shop/orders/OrderController.java"): """class OrderController {
@PostMapping("/orders")
public void create() { save(); }
public void save() {}
}""",
        Path("src/main/java/com/shop/billing/BillingService.java"): """class BillingService {
public void charge() { save(); }
public void save(String value) {}
public void save(Integer value) {}
}""",
        Path("src/main/java/com/shop/shared/Ids.java"): "class Ids {\npublic void create() {}\n}",
        Path("src/main/java/com/shop/util/Log.java"): "class Log {\npublic void write() {}\n}",
    }
    spec = {"id": "shop"}
    from scanner.schema import Schema

    build_internals(group, Path("."), [], spec, Schema([], "public"))
    internals = read_service(yaml.safe_dump(spec), "service.yaml").internals
    assert len(internals.domains) == 2
    assert any(module.kind == "shared" and not module.domain for module in internals.modules)
    assert next(op for op in internals.operations if op.symbol.endswith("Log.write()")).kind == "technical"
    billing = next(op for op in internals.operations if op.symbol.endswith("BillingService.charge()"))
    ambiguous = next(edge for edge in internals.edges if edge.source == billing.id and edge.kind == "calls")
    assert ambiguous.status == "unresolved"
    assert len(ambiguous.candidates) == 2


def test_inherited_service_call_is_resolved_to_implementation():
    group = {
        Path("src/main/java/shop/BlankController.java"): """class BlankController {
private final BlankService service;
public void saveBlank() { service.update(); }
}""",
        Path("src/main/java/shop/BlankService.java"): "interface BlankService {}",
        Path("src/main/java/shop/BlankServiceImpl.java"): """class BlankServiceImpl extends BaseService implements BlankService {
String getTableName() { return "records"; }
}""",
        Path("src/main/java/shop/BaseService.java"): """class BaseService {
QueryDSL queryDSL;
public void update() { updateInternal(); }
private void updateInternal() {
    String tableName = getTableName();
    queryDSL.insertOrUpdate(data, tableName, userId, Collections.emptyMap());
}
}""",
        Path("src/main/java/shop/OtherService.java"): "interface OtherService {}",
        Path("src/main/java/shop/OtherServiceImpl.java"): """class OtherServiceImpl extends BaseService implements OtherService {
String getTableName() { return "others"; }
}""",
        Path("src/main/java/shop/OtherController.java"): """class OtherController {
private final OtherService service;
public void saveOther() { service.update(); }
}""",
    }
    spec = {"id": "shop"}
    from scanner.schema import Schema

    build_internals(group, Path("."), [], spec, Schema([], "public"))
    operations = {operation["name"]: operation["id"] for operation in spec["internals"]["operations"]}
    assert any(
        edge["from"] == operations["saveBlank"]
        and edge["to"] == operations["update"]
        and edge["type"] == "calls"
        and edge["status"] == "code"
        for edge in spec["internals"]["edges"]
    )
    outputs = {item["id"]: item["name"] for item in spec["internals"]["outputs"]}
    writes = {
        (edge["from"], outputs[edge["to"]])
        for edge in spec["internals"]["edges"]
        if edge["type"] == "writes"
    }
    assert writes == {
        (operations["saveBlank"], "public.records"),
        (operations["saveOther"], "public.others"),
    }


def test_duplicate_symbols_get_distinct_operation_ids():
    group = {
        Path("src/orders.js"): """function load() {}
function load() {}
"""
    }
    spec = {"id": "shop"}
    from scanner.schema import Schema

    build_internals(group, Path("."), [], spec, Schema([], "public"))
    internals = read_service(yaml.safe_dump(spec), "service.yaml").internals
    operations = [operation for operation in internals.operations if operation.name == "load"]
    assert len(operations) == 2
    assert len({operation.id for operation in operations}) == 2


def test_java_casts_are_not_arrow_function_operations():
    group = {
        Path("src/main/java/com/shop/orders/OrderService.java"): """class OrderService {
void first() {
    var principal = (UserPrincipal) context.getPrincipal();
}
void second() {
    var principal = (UserPrincipal) context.getPrincipal();
}
}"""
    }
    spec = {"id": "shop"}
    from scanner.schema import Schema

    build_internals(group, Path("."), [], spec, Schema([], "public"))
    internals = read_service(yaml.safe_dump(spec), "service.yaml").internals
    assert {operation.name for operation in internals.operations} == {"first", "second"}


def test_long_generated_symbols_fit_service_schema():
    dependencies = ",".join(f"Dependency{i} dependency{i}" for i in range(30))
    group = {
        Path("src/main/java/com/shop/orders/OrderService.java"): (
            "class OrderService {\n"
            f"public OrderService({dependencies}) {{}}\n"
            "}"
        )
    }
    spec = {"id": "shop"}
    from scanner.schema import Schema

    build_internals(group, Path("."), [], spec, Schema([], "public"))
    internals = read_service(yaml.safe_dump(spec), "service.yaml").internals
    operation = next(op for op in internals.operations if op.name == "OrderService")
    assert len(operation.symbol) == 400
    assert operation.symbol.endswith("…")


def test_manual_rules_survive_line_shift_and_report_deleted_module():
    current = {
        "domains": [],
        "modules": [{"id": "auto", "name": "Auto", "status": "inferred"}],
        "inputs": [],
        "operations": [
            {"id": "op", "name": "create", "symbol": "orders.create", "evidence": ["src/orders.py:30"]}
        ],
        "outputs": [],
        "edges": [],
    }
    old = {
        "domains": [],
        "modules": [{"id": "manual", "name": "Orders", "paths": ["src/"], "status": "manual"}],
        "inputs": [],
        "operations": [{"id": "op", "name": "create", "symbol": "orders.create", "status": "manual"}],
        "outputs": [],
        "edges": [],
        "rules": [{"id": "keep", "kind": "module", "target": "manual", "action": "assign", "paths": ["src/"]}],
    }
    merge_manual(current, old)
    assert current["operations"][0]["module"] == "manual"
    current["operations"] = []
    merge_manual(current, old)
    assert current["modules"][-1]["missing"]
    assert current["conflicts"][0]["kind"] == "module"


def test_internal_editor_and_trace_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine

    from app import main
    from app.storage import metadata

    engine = create_engine("sqlite:///" + str(tmp_path / "editor.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(main, "engine", engine)
    with TestClient(main.app) as client:
        preview = client.post(
            "/api/import/v2/preview",
            files={"files": ("service.yaml", service_with_internals())},
        )
        assert client.post(
            "/api/import/v2/apply", json={"token": preview.json()["token"]}
        ).status_code == 200
        service = client.get("/api/catalog").json()["nodes"][0]
        internals = service["internals"]
        internals["domains"].append({"id": "sales", "name": "Продажи"})
        internals["modules"][0]["domain"] = "sales"
        response = client.patch(
            "/api/internals",
            json={
                "service": "service:orders",
                "revision": 1,
                "internals": internals,
            },
        )
        assert response.status_code == 200, response.text
        updated = response.json()
        assert updated["revision"] == 2
        module = updated["nodes"][0]["internals"]["modules"][0]
        assert module["status"] == "manual"
        assert any(rule["kind"] == "domain" for rule in updated["nodes"][0]["internals"]["rules"])
        traced = client.get(
            "/api/internals/trace",
            params={
                "service": "service:orders",
                "start": "table",
                "direction": "in",
                "revision": 2,
            },
        )
        assert traced.status_code == 200
        assert traced.json()["paths"][0]["complete"]
        assert client.patch(
            "/api/internals",
            json={"service": "service:orders", "revision": 1, "internals": internals},
        ).status_code == 409
    engine.dispose()


def test_internal_ai_selection_and_stale_draft(tmp_path, monkeypatch):
    import json

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine

    from app import main, projects
    from app.storage import metadata
    from scanner import review

    root = tmp_path / "shop"
    root.mkdir()
    (root / "requirements.txt").write_text("fastapi")
    (root / "main.py").write_text(
        "app = FastAPI()\n@app.post('/orders')\ndef create():\n    return {'ok': True}\n"
    )
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(tmp_path))
    monkeypatch.delenv("DOCVIEWER_AI_MODEL", raising=False)
    monkeypatch.delenv("DOCVIEWER_AI_URL", raising=False)
    engine = create_engine("sqlite:///" + str(tmp_path / "ai.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(projects, "engine", engine)
    answer = {}

    def request(self, path, payload=None):
        if payload is None:
            return {"data": [{"id": "test"}]}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    monkeypatch.setattr(review.ModelClient, "request", request)
    with TestClient(main.app) as client:
        created = client.post(
            "/api/projects", json={"name": "Shop", "folder": str(root)}
        )
        assert created.status_code == 200, created.text
        pid = created.json()["id"]
        service = next(n for n in created.json()["nodes"] if n["kind"] == "service")
        internals = service["internals"]
        operation = internals["operations"][0]
        module = internals["modules"][0]
        selection = {"project": pid, "service": service["id"], "revision": 1}
        answer.update(
            {
                "domains": [
                    {
                        "module": module["id"],
                        "domain": "Продажи",
                        "evidence": operation["evidence"],
                    }
                ],
                "operations": [
                    {
                        "id": operation["id"],
                        "description": "Создаёт заказ",
                        "evidence": operation["evidence"],
                    },
                    {
                        "id": operation["id"],
                        "description": "Недоказанное",
                        "evidence": ["secret.py:1"],
                    },
                ],
            }
        )
        suggested = client.post("/api/internals/suggest", json=selection)
        assert suggested.status_code == 200, suggested.text
        draft = suggested.json()
        assert len(draft["domains"]) == 1
        assert len(draft["operations"]) == 1
        applied = client.post(
            "/api/internals/apply",
            json={**selection, "token": draft["token"], "domains": [0], "operations": []},
        )
        assert applied.status_code == 200, applied.text
        updated = next(n for n in applied.json()["nodes"] if n["kind"] == "service")
        assert updated["internals"]["operations"][0].get("description", "") == ""
        assert updated["internals"]["modules"][0]["domain"]
        assert client.post(
            "/api/internals/apply",
            json={**selection, "token": draft["token"], "domains": [0]},
        ).status_code == 409
    engine.dispose()


@pytest.mark.parametrize("language", ["python", "java", "typescript"])
def test_reference_examples(language, tmp_path, monkeypatch):
    import json

    from app.internals import Internals
    from app.export import offline

    root = Path(__file__).parents[1] / "examples" / "internals" / language
    expected = json.loads((root / "expected.json").read_text())
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    args = [str(root), "--output", str(tmp_path / "out"), "--no-ai", "--non-interactive"]
    model = run(args)
    assert run(args) == model
    service = next(node for node in model["nodes"] if node["kind"] == "service")
    internals = Internals.model_validate(service["internals"])
    operations = {operation.name: operation.id for operation in internals.operations}
    inputs = list(internals.inputs)
    for wanted in expected["paths"]:
        label = wanted["input"]
        if label == "schedule":
            entry = next(item for item in inputs if item.kind == "schedule")
        elif label.startswith("topic:"):
            entry = next(item for item in inputs if item.kind == "topic" and item.name == label.split(":", 1)[1])
        else:
            entry = next(item for item in inputs if item.endpoint == label)
        result = trace(internals, entry.id, include_inferred=True, depth=12)
        visited = {uid for path in result["paths"] for uid in path["nodes"]}
        assert {operations[name] for name in wanted["operations"]} <= visited
        visited_outputs = {uid for path in result["paths"] for uid in path["nodes"] if uid in {out.id for out in internals.outputs}}
        if wanted.get("write"):
            assert any(f"{internals_node.namespace}.{internals_node.table}" == wanted["write"] and internals_node.id in visited_outputs for internals_node in internals.outputs)
        if wanted.get("read"):
            assert any(f"{internals_node.namespace}.{internals_node.table}" == wanted["read"] and internals_node.id in visited_outputs for internals_node in internals.outputs)
        if wanted.get("publish"):
            assert any(internals_node.topic == wanted["publish"] and internals_node.id in visited_outputs for internals_node in internals.outputs)
        else:
            assert not any(internals_node.kind == "topic" and internals_node.id in visited_outputs for internals_node in internals.outputs)
        if "write" in wanted and wanted["write"] is None:
            assert not any(internals_node.kind == "database" and internals_node.id in visited_outputs for internals_node in internals.outputs)
        assert not any(path["cycle"] for path in result["paths"])
    if expected.get("inferred_cross_file_calls"):
        assert any(edge.status == "inferred" for edge in internals.edges)
    page = offline(model)
    assert "INSERT INTO orders" not in page
    assert "internals_version" in page
    archive = (tmp_path / "out" / "viewer-import.zip").read_bytes()
    restored = catalog(merge({}, unpack([("viewer-import.zip", archive)])))
    assert restored["nodes"] == model["nodes"]


def test_large_internal_graph_is_bounded():
    import time

    from app.internals import Internals

    count = 650
    internals = Internals.model_validate(
        {
            "inputs": [{"id": f"in-{i}", "kind": "http", "name": f"POST /{i}"} for i in range(count)],
            "operations": [{"id": "write", "name": "write", "symbol": "orders.write"}],
            "outputs": [{"id": "table", "kind": "database", "name": "public.orders"}],
            "edges": [
                *[
                    {"from": f"in-{i}", "to": "write", "type": "handles"}
                    for i in range(count)
                ],
                {"from": "write", "to": "table", "type": "writes"},
                {"from": "write", "to": "write", "type": "calls"},
            ],
        }
    )
    started = time.perf_counter()
    result = trace(internals, "table", direction="in")
    elapsed = time.perf_counter() - started
    assert result["limited"]
    assert len(result["paths"]) == 500
    assert any(path["cycle"] for path in trace(internals, "in-0")["paths"])
    assert elapsed < 5
    print(f"internals benchmark: {count} inputs, {len(result['paths'])} paths, {elapsed:.4f}s")


def test_websocket_cli_files_and_webhook_response(tmp_path, monkeypatch):
    from scanner.code import extract

    source = """@app.websocket('/ws')
def messages():
    parser = argparse.ArgumentParser()
    data = open('orders.json')
@app.post('/callbacks/payment')
def callback():
    return {'ok': True}
"""
    facts = extract(Path("app.py"), source)
    assert {fact["kind"] for fact in facts} >= {"websocket", "cli", "file", "endpoint"}
    root = tmp_path / "callbacks"
    root.mkdir()
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    (root / "requirements.txt").write_text("fastapi")
    (root / "app.py").write_text(source)
    model = run([str(root), "--no-ai", "--non-interactive"])
    internals = next(n for n in model["nodes"] if n["kind"] == "service")["internals"]
    assert any(item["kind"] == "webhook" for item in internals["inputs"])
    response = next(item for item in internals["outputs"] if item["kind"] == "http_response")
    edge = next(edge for edge in internals["edges"] if edge["to"] == response["id"])
    assert edge["type"] == "returns"
    assert not any(edge["kind"] == "http_response" for edge in model["edges"])
    js = extract(
        Path("socket.ts"),
        "class Socket { @OnMessage() receive() { fs.writeFileSync('orders.json', data); socket.send(data); } }",
    )
    assert {(fact["kind"], fact.get("op")) for fact in js} >= {
        ("websocket", "consume"),
        ("websocket", "publish"),
        ("file", "write"),
    }


def test_manual_decisions_after_rescan_and_deleted_module(tmp_path, monkeypatch):
    import json

    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine

    from app import main, projects
    from app.storage import metadata

    root = tmp_path / "orders"
    root.mkdir()
    (root / "requirements.txt").write_text("fastapi")
    (root / "schema.sql").write_text("CREATE TABLE orders(id INT);")
    source = """app = FastAPI()
@app.post('/orders')
def create():
    save()
def save():
    session.execute('INSERT INTO orders VALUES (1)')
"""
    (root / "app.py").write_text(source)
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(tmp_path))
    engine = create_engine("sqlite:///" + str(tmp_path / "rescan.db"))
    metadata.create_all(engine)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(projects, "engine", engine)
    with TestClient(main.app) as client:
        created = client.post(
            "/api/projects", json={"name": "Orders", "folder": str(root)}
        ).json()
        pid = created["id"]
        service = next(node for node in created["nodes"] if node["kind"] == "service")
        internals = service["internals"]
        rejected = next(edge for edge in internals["edges"] if edge["type"] == "calls")
        key = edge_key(rejected)
        internals["edges"] = [edge for edge in internals["edges"] if edge_key(edge) != key]
        internals["modules"].append(
            {
                "id": "manual-orders",
                "name": "Заказы",
                "paths": ["app.py"],
                "kind": "functional",
                "status": "manual",
                "evidence": [],
            }
        )
        for operation in internals["operations"]:
            operation["module"] = "manual-orders"
            operation["status"] = "manual"
        internals["rules"].append(
            {
                "id": "reject-call",
                "kind": "edge",
                "target": key,
                "action": "reject",
                "reason": "Проверено",
                "evidence": [],
            }
        )
        edited = client.patch(
            "/api/internals",
            json={"project": pid, "service": service["id"], "revision": 1, "internals": internals},
        )
        assert edited.status_code == 200, edited.text
        (root / "app.py").write_text("\n\n\n" + source)
        rescanned = client.post(f"/api/projects/{pid}/rescan")
        assert rescanned.status_code == 200, rescanned.text
        current = next(node for node in rescanned.json()["nodes"] if node["kind"] == "service")["internals"]
        assert current["operations"][0]["module"] == "manual-orders"
        assert all(edge_key(edge) != key for edge in current["edges"])
        legacy = client.get(
            "/api/export/project",
            params={"project": pid, "revision": 3, "schema_version": 1},
        )
        assert legacy.status_code == 200, legacy.text
        with zipfile.ZipFile(io.BytesIO(legacy.content)) as bundle:
            spec = yaml.safe_load(bundle.read("services/orders/service.yaml"))
            assert "internals" not in spec
            architecture = json.loads(bundle.read("architecture.json"))
            assert architecture["schema_version"] == 1
            assert all("internals" not in node for node in architecture["nodes"])
            assert json.loads(bundle.read("manifest.json"))["schema_version"] == 1
        (root / "app.py").write_text("app = FastAPI()\n")
        deleted = client.post(f"/api/projects/{pid}/rescan")
        assert deleted.status_code == 200, deleted.text
        current = next(node for node in deleted.json()["nodes"] if node["kind"] == "service")["internals"]
        module = next(module for module in current["modules"] if module["id"] == "manual-orders")
        assert module["missing"]
        assert any(conflict["kind"] == "module" for conflict in current["conflicts"])
    engine.dispose()


def test_conflicting_manual_paths_leave_operation_unassigned():
    current = {
        "domains": [],
        "modules": [],
        "inputs": [],
        "operations": [{"id": "op", "name": "create", "symbol": "orders.create", "evidence": ["src/orders.py:4"]}],
        "outputs": [],
        "edges": [],
    }
    old = {
        "domains": [],
        "modules": [
            {"id": name, "name": name, "paths": ["src/"], "status": "manual"}
            for name in ("orders", "billing")
        ],
        "inputs": [],
        "operations": [],
        "outputs": [],
        "edges": [],
        "rules": [],
    }
    merge_manual(current, old)
    assert current["operations"][0]["module"] is None
    assert current["operations"][0]["status"] == "unresolved"
    conflict = next(item for item in current["conflicts"] if item["target"] == "op")
    assert conflict["candidates"] == ["billing", "orders"]
