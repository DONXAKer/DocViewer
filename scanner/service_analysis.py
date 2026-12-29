"""Schedule independent service analyses after global references are resolved."""

import json
import multiprocessing
import os
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from time import monotonic

from .common import digest, load, save
from .internals import build_internals


def fingerprint(service):
    db = service["schema"]
    return digest(
        [
            "internals-2",
            str(service["path"]),
            [(str(path), digest(text)) for path, text in service["group"].items()],
            service["facts"],
            service["spec"].get("databases", []),
            db.search_path,
            sorted(db.tables),
            service["parsers"],
        ]
    )


def compute(group, path, facts, databases, db):
    spec = {"databases": databases}
    build_internals(group, path, facts, spec, db)
    return spec.get("internals")


def analyze_services(services, state, incremental, progress, workers=None):
    start = monotonic()
    jobs = {}
    total = len(services)
    done = 0

    def accept(sid, result):
        nonlocal done
        if result:
            services[sid]["spec"].update(schema_version=2, internals=result)
        done += 1
        if progress:
            progress("Внутренние связи", sid, done, total)

    for sid, service in services.items():
        key = fingerprint(service)
        path = state / "internals" / (digest(sid) + ".json")
        if incremental:
            try:
                entry = load(path)
            except (OSError, ValueError):
                entry = {}
            if isinstance(entry, dict) and entry.get("key") == key and "data" in entry:
                accept(sid, entry["data"])
                continue
        jobs[sid] = (path, key)

    hits = done

    def inputs(sid):
        s = services[sid]
        return (
            s["group"],
            s["path"],
            s["facts"],
            s["spec"].get("databases", []),
            s["schema"],
        )

    def finish(sid, data):
        path, key = jobs[sid]
        save(path, json.dumps({"key": key, "data": data}, ensure_ascii=False))
        del jobs[sid]
        accept(sid, data)

    order = sorted(jobs, key=lambda sid: -len(services[sid]["group"]))
    count = min(len(jobs), workers or min(4, os.cpu_count() or 1))
    if count > 1 and (workers or sum(len(services[k]["group"]) for k in jobs) >= 100):
        try:
            with ProcessPoolExecutor(
                count, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                tasks = {pool.submit(compute, *inputs(k)): k for k in order}
                for task in as_completed(tasks):
                    finish(tasks[task], task.result())
        except BrokenProcessPool:
            # Completed results are already checkpointed.
            pass
    for sid in list(jobs):
        finish(sid, compute(*inputs(sid)))
    print(f"Внутренние связи · из кеша {hits}/{total} · {monotonic() - start:.2f} с")
