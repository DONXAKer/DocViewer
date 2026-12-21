"""Reversible object identity rules over the original service documents."""

import json

import yaml
from pydantic import BaseModel, Field

from .definitions import reconcile


class MergeRequest(BaseModel):
    project: str = ""
    revision: int = Field(ge=1)
    source: str
    target: str
    undo: bool = False


def compatible(source, target):
    return (
        source["id"] != target["id"]
        and not target.get("missing")
        and (
            source["kind"] == target["kind"]
            or source["kind"] == "external"
            and target["kind"] == "service"
        )
        and source.get("db") == target.get("db")
    )


def changed_rules(model, request):
    rules = list(model.get("object_merges", []))
    pair = [request.source, request.target]
    if request.undo:
        if not rules or rules[-1] != pair:
            raise ValueError("Можно отменить только последнее объединение")
        return rules[:-1]
    nodes = {n["id"]: n for n in model["nodes"]}
    if not (
        all(uid in nodes for uid in pair) and compatible(nodes[pair[0]], nodes[pair[1]])
    ):
        raise ValueError(
            "Выберите два совместимых объекта и существующий основной объект"
        )
    return [*rules, pair]


def write_rules(files, rules):
    """Keep one ordered list in the importable package. Leave other YAML intact."""
    result = files.copy()
    paths = sorted(k for k in files if k.endswith("/service.yaml"))
    for i, path in enumerate(paths):
        if not (i == 0 and rules) and "object_merges" not in files[path]:
            continue
        spec = yaml.safe_load(files[path])
        spec.pop("object_merges", None)
        if i == 0 and rules:
            spec["object_merges"] = [
                {"duplicate": src, "primary": dst} for src, dst in rules
            ]
        result[path] = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
    return result


def combine(target, source):
    target["aliases"] = [
        *target.get("aliases", []),
        source["id"],
        *source.get("aliases", []),
    ]
    for key in ("endpoints", "schedules", "owners"):
        if key in source:
            values = target.setdefault(key, [])
            for value in source[key]:
                if value not in values:
                    values.append(value)
    for key in ("technology", "diagrams"):
        if key in source:
            target[key] = {**source[key], **target.get(key, {})}
    if source.get("engine") and not target.get("engine"):
        target["engine"] = source["engine"]
    if source.get("markdown"):
        target["markdown"] = "\n\n".join(
            filter(None, [target.get("markdown"), source["markdown"]])
        )
    if not source.get("missing"):
        target.pop("missing", None)


def apply_rules(nodes, edges, definitions, rules, warnings):
    """Resolve DB/table identities before reconciling column definitions."""
    redirects = {}

    def final(uid):
        while uid in redirects:
            uid = redirects[uid]
        return uid

    def join(src, dst):
        dst = final(dst)
        if src == dst or src in redirects:
            raise ValueError("Циклическая ссылка при объединении")
        other = nodes.pop(src)
        redirects[src] = dst
        if dst in nodes:
            combine(nodes[dst], other)
        else:
            other.setdefault("aliases", []).append(src)
            other["id"] = dst
            nodes[dst] = other
        if src in definitions:
            definitions[dst].extend(definitions.pop(src))

    for src, dst in rules:
        if src not in nodes or dst not in nodes or nodes[dst].get("missing"):
            warnings.append(f"Объединение отложено · {src} → {dst}")
            continue
        if not compatible(nodes[src], nodes[dst]):
            raise ValueError(f"Несовместимые объекты · {src} → {dst}")
        if nodes[src]["kind"] == "db":
            for uid, table in list(nodes.items()):
                if table.get("db") == src:
                    table["db"] = dst
                    join(uid, f"table:{dst[3:]}:{table['schema']}:{table['name']}")
        join(src, dst)

    for uid, variants in definitions.items():
        reconcile(nodes[uid], variants, warnings)
    for node in nodes.values():
        if "owners" in node:
            node["owners"] = list(dict.fromkeys(final(v) for v in node["owners"]))
        if node.get("missing"):
            warnings.append("Нет описания " + node["id"])
    unique = {}
    for e in edges:
        a, b = final(e["source"]), final(e["target"])
        if a == b and e["source"] != e["target"]:
            continue
        edge = {**e, "source": a, "target": b}
        unique[json.dumps(edge, sort_keys=True)] = edge
    return list(unique.values())
