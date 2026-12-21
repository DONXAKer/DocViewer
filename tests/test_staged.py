import json
from types import SimpleNamespace

import pytest

from app.analysis_jobs import Paused
from scanner.investigate import Explorer
from scanner.review import AI
from scanner.staged import plan, staged, trace


def explore(files):
    return Explorer(
        {n: (False, s.splitlines()) for n, s in files.items()},
        {"nodes": [], "edges": []},
        "service:backend",
    )


@pytest.mark.parametrize(
    ("path", "source"),
    [
        (
            "Orders.java",
            """class Orders {
@GetMapping("/order")
public Order read() { return lookup(); }
@KafkaListener(topics="invoices")
public void receive() { lookup(); }
@Scheduled(fixedRate=1000)
public void refresh() { lookup(); }
private Order lookup() { return repository.find(); }
}""",
        ),
        (
            "Orders.kt",
            """class Orders {
@GetMapping("/order")
fun read() = lookup()
@RabbitListener(queues=["invoices"])
fun receive() = lookup()
@Scheduled(fixedRate=1000)
fun refresh() = lookup()
fun lookup() = repository.find()
}""",
        ),
        (
            "Orders.ts",
            """class Orders {
@Get("/order")
read() { return lookup(); }
@MessagePattern("invoices")
receive() { lookup(); }
@Cron("0 10 * * *")
refresh() { lookup(); }
lookup() { return repository.find(); }
}""",
        ),
    ],
)
def test_language_entry_points(path, source):
    explorer = explore({path: source})
    entries, definitions = plan(explorer, None)
    assert entries == [(0, path, 2), (1, path, 4), (2, path, 6)]
    for _, file, line in entries:
        found = trace(explorer.index, definitions, file, line, 4000)
        assert path + ":8" in found


def test_resume_on_request_budget(tmp_path):
    calls = []

    def request(path, payload):
        query = payload["messages"][1]["content"]
        calls.append(query)
        ref = next(s.split()[0] for s in query.splitlines() if s.startswith("app.py:"))
        return {
            "choices": [
                {
                    "message": {
                        "content": json.dumps({"summary": "Сервис", "sources": [ref]})
                    }
                }
            ]
        }

    client = SimpleNamespace(config=AI(max_requests=1), active=True, request=request)
    explorer = explore({"app.py": "@app.get('/order')\ndef read(): return 42"})
    for _ in range(2):
        with pytest.raises(Paused):
            staged(client, tmp_path, explorer, None)
    report, reused, steps, _ = staged(client, tmp_path, explorer, None)
    assert reused == 2
    assert len(set(calls)) == steps == 3
    assert report["coverage"] == {"API": 1, "Код и конфигурация": 1}


def test_staged_filters_duplicates_before_collecting_connections(tmp_path, monkeypatch):
    from app.analysis_data import Report

    explorer = explore({"app.py": "pass\n" * 52})
    explorer.model["nodes"] = [
        {"id": "service:" + n, "kind": "service"}
        for n in ("backend", "existing", "repeat", "last")
    ]
    explorer.edges.append(
        {
            "source": explorer.uid,
            "target": "service:existing",
            "kind": "call",
            "label": "GET",
        }
    )

    def fragments(*_):
        for i in range(1, 53):
            yield 4, {f"app.py:{i}": "pass"}

    def request(self, title, text, refs, **kwargs):
        ref = next(iter(refs))
        targets = ["existing", "unknown", "repeat"] if ref != "app.py:52" else ["last"]
        return Report(
            summary="Итог",
            sources=[ref],
            connections=[
                {
                    "source": explorer.uid,
                    "target": "service:" + n,
                    "label": "Вызов",
                    "evidence": ref,
                }
                for n in targets
            ],
        )

    monkeypatch.setattr("scanner.staged.chunks", fragments)
    monkeypatch.setattr("scanner.staged.Session.request", request)
    client = SimpleNamespace(config=AI(), active=True)
    data, *_ = staged(client, tmp_path, explorer, None)
    assert [(v["target"], v["evidence"]) for v in data["connections"]] == [
        ("service:repeat", "app.py:1"),
        ("service:last", "app.py:52"),
    ]
