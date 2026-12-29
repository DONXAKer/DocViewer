import base64
import gzip
import json
from pathlib import Path

from app.snapshot import encode, split
from scanner import service_analysis
from scanner.__main__ import run
from scanner.code import extract
from scanner.output import generated_catalog


def test_snapshot_round_trip_and_local_names():
    details = {"operations": [{"name": "find"}], "edges": []}
    model = {
        "nodes": [
            {"id": "../../evil", "internals": details, "markdown": "</script>" * 20000}
        ]
    }
    encoded = json.loads(encode(model))
    assert json.loads(gzip.decompress(base64.b64decode(encoded["gzip"]))) == model
    index, files = split(model)
    entry = index["chunks"]["../../evil"]
    assert index["terms"]["../../evil"] == ["find"]
    assert index["nodes"] == [{"id": "../../evil"}]
    script = files["data/" + entry + ".js"]
    assert "</script>" not in script
    chunk = json.loads(script.split("=", 1)[1][:-1])
    payload = json.loads(gzip.decompress(base64.b64decode(chunk["gzip"])))
    assert {**index["nodes"][0], **payload["../../evil"]} == model["nodes"][0]
    assert "\\u003c" in encode({"value": "</script>"})


def test_independent_services(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "cache"))
    root = tmp_path / "root"
    for name in ("first", "second", "excluded"):
        folder = root / name
        folder.mkdir(parents=True)
        (folder / "main.py").write_text("app = FastAPI()\ndef action(): pass\n")
    (root / ".docviewerignore").write_text("# copy\nexcluded/\n")
    args = [
        str(root),
        "--no-ai",
        "--non-interactive",
        "--output",
        str(tmp_path / "out"),
    ]
    original = run([*args, "--workers", "2"])
    assert len(original["folders"]) == 2
    assert any("Совпадают исходники" in w for w in original["warnings"])
    calls = []
    compute = service_analysis.compute

    def track(group, path, *rest):
        calls.append(str(path))
        return compute(group, path, *rest)

    monkeypatch.setattr(service_analysis, "compute", track)
    assert run(args)["nodes"] == original["nodes"]
    assert not calls
    (root / "second/main.py").write_text("app = FastAPI()\ndef another(): pass\n")
    run(args)
    assert calls == ["second"]
    history = json.loads((tmp_path / "out/changes.json").read_text())
    assert history["history"][-1]["changed"] == ["service:second"]
    run([*args, "--no-incremental", "--workers", "1"])
    assert calls == ["second", "first", "second"]


def test_normalized_calls():
    facts = extract(
        Path("Gateway.java"),
        """
        import software.amazon.awssdk.services.s3.S3Client;
        import org.springframework.mail.javamail.JavaMailSender;
        import okhttp3.Request;
        import com.querydsl.jpa.impl.JPAQueryFactory;
        class Gateway {
          S3Client bucket;
          JavaMailSender sender;
          AccountRepository customRepository;
          void run() {
            bucket.putObject(request);
            sender.send(message);
            other.send(message);
            customRepository.findAll();
            QInvoice item = QInvoice.invoice;
            query.selectFrom(item);
            new Request.Builder().url("https://example.org/items?private=1");
          }
        }
    """,
    )
    assert {f["resource"] for f in facts if f["kind"] == "integration"} == {
        "s3",
        "mail",
    }
    assert {f["name"] for f in facts if f["kind"] == "model_access"} == {
        "Invoice",
        "Account",
    }
    assert [f["target"] for f in facts if f["kind"] == "call"] == [
        "https://example.org/items"
    ]


def test_local_catalog_not_limited_by_upload_count():
    files = {f"s{i}/service.yaml": f"id: s{i}\n" for i in range(501)}
    assert len(generated_catalog(files)["nodes"]) == 501


def test_database_detail_group():
    index, files = split(
        {
            "nodes": [
                {"id": "db:one"},
                {"id": "table:a", "db": "db:one", "fields": [{"name": "alpha"}]},
                {"id": "table:b", "db": "db:one", "fields": [{"name": "beta"}]},
            ]
        }
    )
    assert list(index["chunks"]) == ["db:one"]
    assert len(files) == 1
    assert index["terms"]["table:b"] == ["beta"]
    assert all("fields" not in node for node in index["nodes"])


def test_platforms_and_contracts(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "cache"))
    root = tmp_path / "workspace"
    worker = root / "edge"
    functions = root / "api/netlify/functions"
    worker.mkdir(parents=True)
    functions.mkdir(parents=True)
    (worker / "wrangler.toml").write_text('main = "main.js"')
    (worker / "main.js").write_text("export default { async fetch(request) {} }")
    (root / "api/netlify.toml").write_text("[functions]")
    (functions / "report.js").write_text("exports.handler = async () => {}")
    (worker / "api.wsdl").write_text(
        '<definitions><portType><operation name="Submit"/></portType></definitions>'
    )
    model = run([str(root), "--no-ai", "--non-interactive"])
    nodes = {n["id"]: n for n in model["nodes"]}
    assert "HTTP /*" in nodes["service:edge"]["endpoints"]
    assert "HTTP /.netlify/functions/report" in nodes["service:api"]["endpoints"]
    assert "SOAP Submit" in nodes["service:edge"]["markdown"]
    assert not model["edges"]


def test_local_documents_keep_validation():
    import pytest

    for text in ("id: a\nid: b\n", "id: &a a\nname: *a\n", "id: a\nunknown: true\n"):
        with pytest.raises(ValueError):
            generated_catalog({"a/service.yaml": text})


def test_adapters_only_match_executable_code():
    from scanner.adapters import project_facts

    rows = extract(
        Path("Gateway.java"),
        """
        import com.querydsl.jpa.impl.JPAQueryFactory;
        import software.amazon.awssdk.services.s3.S3Client;
        class Gateway {
            S3Client bucket;
            QItem item = QItem.item;
            String log = "query.delete(item); bucket.putObject(data);";
            /* query.update(item); */
            void work() { query.selectFrom(item); }
        }
    """,
    )
    assert [(r["source"], r["op"]) for r in rows if r["kind"] == "model_access"] == [
        ("Gateway.java:9", "read")
    ]
    assert not any(r["kind"] == "integration" for r in rows)
    group = {
        Path("wrangler.toml"): "",
        Path("index.js"): """
            /* export default { async fetch(request) {} } */
            const sample = `addEventListener("fetch", handle)`;
            // addEventListener("fetch", handle)
        """,
    }
    assert not list(project_facts(Path("."), group))
    group[Path("index.js")] += '\naddEventListener("fetch", handle)'
    assert [r["source"] for r in project_facts(Path("."), group)] == ["index.js:6"]
    assert not extract(
        Path("netlify/functions/test.js"), 'const text = "exports.handler = foo";'
    )
