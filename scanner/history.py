"""Bounded change log over public graph snapshots, independent of source language."""

from datetime import UTC, datetime

from .common import digest, load


def changes(previous, current):
    def index(model):
        return {node["id"]: node for node in model.get("nodes", [])}

    def links(model):
        return {digest(edge): edge for edge in model.get("edges", [])}

    before, after = index(previous), index(current)
    old, new = links(previous), links(current)
    return {
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "changed": sorted(
            k for k in before.keys() & after.keys() if before[k] != after[k]
        ),
        "links_added": [new[k] for k in sorted(new.keys() - old.keys())],
        "links_removed": [old[k] for k in sorted(old.keys() - new.keys())],
    }


def history(out, model):
    log = load(out / "changes.json").get("history", [])
    previous = load(out / "architecture.json")
    if previous:
        delta = changes(previous, model)
        if any(delta.values()):
            log.append({"at": datetime.now(UTC).isoformat(), **delta})
    return {"history": log[-20:]}
