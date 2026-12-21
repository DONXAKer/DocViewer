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
