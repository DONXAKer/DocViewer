import json
import re
from collections import defaultdict
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,159}$")]
Evidence = Annotated[
    str,
    Field(
        min_length=4,
        max_length=400,
        pattern=r"^[^\\\x00-\x1f]+:[1-9]\d*$",
    ),
]
Status = Literal["code", "manual", "inferred", "unresolved"]
SECRET = re.compile(
    r"(?i)password|passwd|secret|token|api[_-]?key|credential|authorization|private[_-]?key|bearer\s"
)
EXECUTION = {"handles", "calls", "dispatches", "publishes", "reads", "writes", "returns"}
BOUNDARY = {"subscribes", "schedules"}
STRUCTURAL = {"implements", "depends_on"}


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, populate_by_name=True)

    @model_validator(mode="after")
    def check_evidence(self):
        for ref in getattr(self, "evidence", []):
            path = ref.rsplit(":", 1)[0]
            if (
                path.startswith("/")
                or ".." in path.split("/")
                or SECRET.search(path)
            ):
                raise ValueError("Некорректная или чувствительная ссылка на исходник")
        return self


class Domain(Spec):
    id: Id
    name: str = Field(min_length=1, max_length=160)
    description: str = Field("", max_length=4000)
    status: Status = "manual"


class Module(Spec):
    id: Id
    name: str = Field(min_length=1, max_length=160)
    domain: Id | None = None
    paths: list[str] = Field(default_factory=list, max_length=200)
    kind: Literal["functional", "technical", "shared"] = "functional"
    status: Status = "manual"
    missing: bool = False
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def check_paths(self):
        for path in self.paths:
            if (
                not path
                or path.startswith(("/", "\\"))
                or "\\" in path
                or ".." in path.split("/")
                or SECRET.search(path)
            ):
                raise ValueError("Некорректный или чувствительный путь модуля")
        return self


class Input(Spec):
    id: Id
    kind: str = Field(min_length=1, max_length=60)
    name: str = Field("", max_length=240)
    endpoint: str = Field("", max_length=240)
    symbol: str = Field("", max_length=300)
    description: str = Field("", max_length=4000)
    broker: str = Field("", max_length=100)
    topic: str = Field("", max_length=100)
    queue: str = Field("", max_length=100)
    technical: bool = False
    status: Status = "code"
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)


class Operation(Spec):
    id: Id
    module: Id | None = None
    name: str = Field(min_length=1, max_length=240)
    symbol: str = Field(min_length=1, max_length=400)
    description: str = Field("", max_length=4000)
    layer: str = Field("", max_length=80)
    kind: Literal["business", "technical"] = "business"
    status: Status = "code"
    missing: bool = False
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)


class Output(Spec):
    id: Id
    kind: str = Field(min_length=1, max_length=60)
    name: str = Field("", max_length=240)
    endpoint: str = Field("", max_length=240)
    resource: str = Field("", max_length=240)
    database: str = Field("", max_length=100)
    namespace: str = Field("", max_length=100, alias="schema")
    table: str = Field("", max_length=160)
    cache: str = Field("", max_length=100)
    broker: str = Field("", max_length=100)
    topic: str = Field("", max_length=100)
    queue: str = Field("", max_length=100)
    event: str = Field("", max_length=160)
    path: str = Field("", max_length=300)
    access: Literal["read", "write"] | None = None
    description: str = Field("", max_length=4000)
    technical: bool = False
    status: Status = "code"
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)


class Edge(Spec):
    source: Id = Field(alias="from")
    target: str = Field("", alias="to", max_length=160)
    kind: Literal[
        "handles",
        "calls",
        "dispatches",
        "publishes",
        "subscribes",
        "reads",
        "writes",
        "schedules",
        "returns",
        "implements",
        "depends_on",
    ] = Field(alias="type")
    status: Status = "code"
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)
    candidates: list[Id] = Field(default_factory=list, max_length=100)
    reason: str = Field("", max_length=1000)

    @model_validator(mode="after")
    def check_target(self):
        if self.status == "unresolved":
            if not self.target and not self.candidates:
                raise ValueError("Неразрешённый переход требует target или candidates")
        elif not self.target:
            raise ValueError("Разрешённый переход требует to")
        if self.status != "unresolved" and self.candidates:
            raise ValueError("Кандидаты допустимы только для unresolved")
        return self


class Rule(Spec):
    id: Id
    kind: Literal["module", "domain", "edge"]
    target: str = Field(min_length=1, max_length=500)
    action: Literal["assign", "confirm", "reject"]
    module: Id | None = None
    domain: Id | None = None
    paths: list[str] = Field(default_factory=list, max_length=200)
    reason: str = Field("", max_length=1000)
    evidence: list[Evidence] = Field(default_factory=list, max_length=100)


class Conflict(Spec):
    kind: Literal["module", "domain", "edge", "resource"]
    target: str = Field(min_length=1, max_length=500)
    reason: str = Field(min_length=1, max_length=1000)
    candidates: list[str] = Field(default_factory=list, max_length=100)


class Internals(Spec):
    internals_version: Literal[1] = 1
    domains: list[Domain] = Field(default_factory=list, max_length=1000)
    modules: list[Module] = Field(default_factory=list, max_length=5000)
    inputs: list[Input] = Field(default_factory=list, max_length=5000)
    operations: list[Operation] = Field(default_factory=list, max_length=10000)
    outputs: list[Output] = Field(default_factory=list, max_length=10000)
    edges: list[Edge] = Field(default_factory=list, max_length=30000)
    rules: list[Rule] = Field(default_factory=list, max_length=10000)
    conflicts: list[Conflict] = Field(default_factory=list, max_length=5000)

    @model_validator(mode="after")
    def check_references(self):
        groups = (self.domains, self.modules, self.inputs, self.operations, self.outputs)
        ids = [item.id for group in groups for item in group]
        if len(ids) != len(set(ids)):
            raise ValueError("Повторяющийся ID во внутренней карте")
        known = set(ids)
        domains = {item.id for item in self.domains}
        modules = {item.id for item in self.modules}
        for module in self.modules:
            if module.domain and module.domain not in domains:
                raise ValueError(f"Неизвестный домен {module.domain}")
        for operation in self.operations:
            if operation.module and operation.module not in modules:
                raise ValueError(f"Неизвестный модуль {operation.module}")
        edge_keys = set()
        for edge in self.edges:
            if edge.source not in known:
                raise ValueError(f"Неизвестный источник перехода {edge.source}")
            refs = ([edge.target] if edge.target else []) + edge.candidates
            missing = set(refs) - known
            if missing:
                raise ValueError("Неизвестная цель перехода " + ", ".join(sorted(missing)))
            key = edge_key(edge)
            if key in edge_keys:
                raise ValueError("Повторяющийся переход " + key)
            edge_keys.add(key)
        rule_ids = [rule.id for rule in self.rules]
        if len(rule_ids) != len(set(rule_ids)):
            raise ValueError("Повторяющийся ID ручного правила")
        return self


def edge_key(edge):
    if isinstance(edge, Edge):
        source, target, kind = edge.source, edge.target, edge.kind
        status, candidates = edge.status, edge.candidates
    else:
        source = edge.get("source", edge.get("from"))
        target = edge.get("target", edge.get("to", ""))
        kind = edge.get("kind", edge.get("type"))
        status, candidates = edge.get("status"), edge.get("candidates", [])
    key = [source, target, kind]
    if status == "unresolved" and not target:
        key.extend(sorted(candidates))
    return json.dumps(key, ensure_ascii=False, separators=(",", ":"))


def node_map(internals):
    return {
        item.id: item
        for group in (
            internals.inputs,
            internals.operations,
            internals.outputs,
            internals.modules,
            internals.domains,
        )
        for item in group
    }


def trace(
    internals,
    start,
    direction="out",
    depth=8,
    include_inferred=False,
    access="all",
    limit=500,
):
    nodes = node_map(internals)
    if start not in nodes:
        raise KeyError(start)
    outgoing = defaultdict(list)
    incoming = defaultdict(list)
    unresolved = defaultdict(list)
    for edge in internals.edges:
        if edge.kind not in EXECUTION:
            continue
        if access != "all" and edge.kind in {"reads", "writes"}:
            if edge.kind != ("reads" if access == "read" else "writes"):
                continue
        if edge.status == "unresolved":
            unresolved[edge.source].append(edge)
            continue
        if edge.status == "inferred" and not include_inferred:
            continue
        outgoing[edge.source].append(edge)
        incoming[edge.target].append(edge)
    adjacency = outgoing if direction == "out" else incoming
    output_ids = {item.id for item in internals.outputs}
    input_ids = {item.id for item in internals.inputs}
    paths = []
    visits = 0

    def walk(path, edges):
        nonlocal visits
        if len(paths) >= limit or visits >= 10000:
            return
        visits += 1
        current = path[-1]
        terminal = current in (output_ids if direction == "out" else input_ids)
        candidates = unresolved[current] if direction == "out" else []
        if not edges and not adjacency[current] and not candidates:
            return
        if terminal or len(edges) >= depth or not adjacency[current] or candidates:
            paths.append(
                {
                    "nodes": path.copy(),
                    "edges": edges.copy(),
                    "complete": terminal and not candidates,
                    "cycle": False,
                    "truncated": len(edges) >= depth and bool(adjacency[current]),
                    "unresolved": [edge_key(edge) for edge in candidates],
                }
            )
            if terminal:
                return
        for edge in adjacency[current]:
            other = edge.target if direction == "out" else edge.source
            if other in path:
                paths.append(
                    {
                        "nodes": path + [other],
                        "edges": edges + [edge_key(edge)],
                        "complete": False,
                        "cycle": True,
                        "cycle_to": other,
                        "truncated": False,
                        "unresolved": [],
                    }
                )
                continue
            walk(path + [other], edges + [edge_key(edge)])
            if len(paths) >= limit:
                break

    walk([start], [])
    return {
        "start": start,
        "direction": direction,
        "paths": paths,
        "limited": len(paths) >= limit or visits >= 10000,
        "nodes": {
            uid: node.model_dump(exclude_none=True)
            for path in paths
            for uid in path["nodes"]
            if (node := nodes.get(uid))
        },
        "edges": {
            key: edge.model_dump(by_alias=True, exclude_none=True)
            for edge in internals.edges
            if (key := edge_key(edge)) in {key for path in paths for key in path["edges"]}
        },
    }


def aggregate(internals, include_inferred=False):
    operations = {item.id: item for item in internals.operations}
    modules = {item.id: item for item in internals.modules}
    edges = defaultdict(list)
    for edge in internals.edges:
        if edge.status == "unresolved" or (edge.status == "inferred" and not include_inferred):
            continue
        if edge.kind in STRUCTURAL:
            source, target = edge.source, edge.target
        else:
            source_op, target_op = operations.get(edge.source), operations.get(edge.target)
            if not source_op or not target_op or not source_op.module or not target_op.module:
                continue
            source, target = source_op.module, target_op.module
        if source != target:
            edges[source, target, edge.kind].append(edge_key(edge))
    return {
        "modules": [module.model_dump(exclude_none=True) for module in modules.values()],
        "domains": [domain.model_dump(exclude_none=True) for domain in internals.domains],
        "edges": [
            {"source": source, "target": target, "kind": kind, "calls": calls}
            for (source, target, kind), calls in sorted(edges.items())
        ],
    }


def validate_resources(internals, nodes):
    for output in internals.outputs:
        refs = []
        if output.resource:
            refs.append(output.resource)
        if output.database:
            refs.append("db:" + output.database)
            if output.table:
                refs.append(
                    f"table:{output.database}:{output.namespace or 'public'}:{output.table}"
                )
        if output.cache:
            refs.append("cache:" + output.cache)
        if output.broker and (output.topic or output.queue):
            kind = "topic" if output.topic else "queue"
            refs.append(f"{kind}:{output.broker}:{output.topic or output.queue}")
        for ref in refs:
            if ref not in nodes:
                raise ValueError(f"Неизвестный ресурс внутренней карты {ref}")
