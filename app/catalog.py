import io
import json
import zipfile
import zlib
from collections import defaultdict
from pathlib import PurePosixPath as Path

import networkx as nx

from .analysis_data import attach_reports
from .format import check_manifest
from .importers import merge, read_service
from .importers.v1 import Service
from .internals import validate_resources
from .object_merge import apply_rules
from .plant import parse
from .schema_choices import apply_decisions

__all__ = ["LIMIT", "Service", "catalog", "explore", "merge", "read_service", "unpack"]

LIMIT = 8 * 1024 * 1024


def unpack(uploads):
    files = {}
    size = 0
    seen_manifest = False

    def add(name, data):
        nonlocal size, seen_manifest
        size += len(data)
        path = Path(name)
        if path == Path("manifest.json"):
            if seen_manifest or size > LIMIT:
                raise ValueError("Повторный или слишком большой манифест")
            seen_manifest = True
            check_manifest(data.decode("utf-8-sig"), path)
            return
        if size > LIMIT or len(files) >= 500:
            raise ValueError("Максимум 500 файлов и 8 МБ после распаковки")
        if path.is_absolute() or ".." in path.parts or path in files or "\\" in name:
            raise ValueError("Недопустимый или повторный путь " + name)
        if path.suffix.lower() not in (".yaml", ".yml", ".puml", ".md"):
            raise ValueError("Неизвестный формат " + name)
        try:
            files[path] = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{path} — требуется UTF-8") from exc
        if "\x00" in files[path]:
            raise ValueError(f"{path} — недопустимый нулевой байт")

    for name, data in uploads:
        if name.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    for item in archive.infolist():
                        if (
                            item.is_dir()
                            or item.filename.startswith("__MACOSX/")
                            or item.filename.endswith(".DS_Store")
                        ):
                            continue
                        if size + item.file_size > LIMIT or item.flag_bits & 1:
                            raise ValueError("Слишком большой или зашифрованный ZIP")
                        add(item.filename, archive.read(item))
            except (
                zipfile.BadZipFile,
                NotImplementedError,
                EOFError,
                zlib.error,
            ) as exc:
                raise ValueError("Неверный ZIP") from exc
        else:
            add(name, data)
    return files


def catalog(docs, *, validated=None):
    nodes, edges, warnings = {}, {}, []
    definitions = defaultdict(list)
    migration_links = set()
    decisions = {}
    rules = []
    reports = {}
    versions = set()
    internal_services = []

    def node(uid, kind, name, **details):
        nodes[uid] = dict(id=uid, kind=kind, name=name, **details)

    def edge(a, b, kind, label="", **details):
        item = dict(source=a, target=b, kind=kind, label=label, **details)
        edges[json.dumps(item, sort_keys=True)] = item

    for key, files in sorted(docs.items()):
        s = (validated or {}).get(key) or read_service(
            files["service.yaml"], key + "/service.yaml"
        )
        versions.add(s.schema_version)
        internals = getattr(s, "internals", None)
        if internals:
            internal_services.append(internals)
        reports.update({uid: r.model_dump() for uid, r in s.ai_reports.items()})
        for d in s.schema_decisions:
            decisions[d.table, d.field] = d.model_dump()
        rules.extend([r.duplicate, r.primary] for r in s.object_merges)
        sid = "service:" + key
        node(
            sid,
            "service",
            s.name or key,
            domain=s.domain,
            owner=s.owner,
            technology=s.technology,
            description=s.description,
            repository=s.repository,
            endpoints=s.endpoints,
            schedules=[job.model_dump() for job in s.schedules],
            **(
                {"internals": internals.model_dump(by_alias=True, exclude_none=True)}
                if internals
                else {}
            ),
            markdown="\n\n".join(
                v for k, v in files.items() if k.lower().endswith(".md")
            ),
        )
        for d in s.dependencies:
            dest = "service:" + d.service if d.service else "external:" + d.external
            if d.external:
                node(dest, "external", d.external)
            sender, receiver = (dest, sid) if d.direction == "in" else (sid, dest)
            edge(
                sender,
                receiver,
                "event" if d.direction == "in" else "call",
                d.protocol,
                endpoint=d.endpoint,
                description=d.description,
            )
        for c in s.caches:
            uid = "cache:" + c.id
            node(uid, "cache", c.id)
            edge(sid, uid, "cache", "/".join(c.access), key=c.key, ttl=c.ttl)
        for op in ("publish", "consume"):
            for m in getattr(s.messaging, op):
                kind = "topic" if m.topic else "queue"
                name = m.topic or m.queue
                uid = f"{kind}:{m.broker}:{name}"
                node(uid, kind, name, broker=m.broker)
                a, b = (sid, uid) if op == "publish" else (uid, sid)
                edge(a, b, op, m.event)
        for db in s.databases:
            uid = "db:" + db.id
            if uid not in nodes:
                node(uid, "db", db.id, engine="", owners=[], diagrams={})
            info = nodes[uid]
            if info["engine"] and db.engine and info["engine"] != db.engine:
                raise ValueError(f"{key} — конфликт движков {db.id}")
            info["engine"] = db.engine or info["engine"]
            if db.owner and sid not in info["owners"]:
                info["owners"].append(sid)
            ops = sorted(set(db.access).union(*(t.access for t in db.tables)))
            edge(
                sid, uid, "database", "/".join(ops), schema=db.namespace, owner=db.owner
            )

            def tid(name, db=db):
                return f"table:{db.id}:{db.namespace}:{name}"

            if db.diagram:
                text = files[db.diagram]
                sources = {}
                path = key + "/" + db.diagram
                variants = {}
                tables, links = parse(text, path, sources=sources, variants=variants)
                info["diagrams"][key + "/" + db.diagram] = text
                for name, fields in tables.items():
                    origin, source = sources.get(name, ("diagram", path))
                    definitions[tid(name)].append(
                        {
                            "service": key,
                            "source": source,
                            "origin": origin,
                            "fields": fields,
                        }
                    )
                    for extra_origin, extra_source, columns in variants.get(name, []):
                        definitions[tid(name)].append(
                            {
                                "service": key,
                                "source": extra_source,
                                "origin": extra_origin,
                                "fields": columns,
                            }
                        )
                    node(
                        tid(name),
                        "table",
                        name,
                        fields=fields,
                        db=uid,
                        schema=db.namespace,
                    )
                for a, b, cardinality, label in links:
                    details = {}
                    for prefix, kind in (("[ORM]", "orm"), ("[LOGICAL]", "logical")):
                        if label.startswith(prefix):
                            details["relationType"] = kind
                            label = label[len(prefix) :].strip()
                            cardinality = cardinality.replace("--", "..")
                            break
                    if not details and sources.get(b, (None,))[0] == "migration":
                        migration_links.add((tid(a), tid(b), label))
                    edge(
                        tid(a), tid(b), "er", label, cardinality=cardinality, **details
                    )
            for table in db.tables:
                edge(sid, tid(table.name), "access", "/".join(table.access))

    # A different service may have supplied the physical FK for this ORM link.
    for key, item in list(edges.items()):
        if (
            item.get("relationType")
            and (item["source"], item["target"], item["label"]) in migration_links
        ):
            del edges[key]

    for item in edges.values():
        dest = item["target"]
        if dest not in nodes:
            kind, name = dest.split(":", 1)
            details = {}
            if kind == "table":
                db, schema, name = name.split(":", 2)
                details = {"db": "db:" + db, "schema": schema, "fields": []}
            node(dest, kind, name, missing=True, **details)
    for internals in internal_services:
        validate_resources(internals, nodes)
    links = apply_rules(nodes, edges.values(), definitions, rules, warnings)
    attach_reports(nodes, links, reports)
    apply_decisions(nodes, decisions.values())
    return {
        **({"schema_decisions": list(decisions.values())} if decisions else {}),
        **({"analyses": reports} if reports else {}),
        "schema_version": max(versions, default=1),
        "nodes": list(nodes.values()),
        "edges": links,
        **({"object_merges": rules} if rules else {}),
        "warnings": warnings,
    }


def explore(model, root, direction, depth):
    graph = nx.DiGraph()
    graph.add_nodes_from(n["id"] for n in model["nodes"])
    graph.add_edges_from(
        (e["source"], e["target"]) for e in model["edges"] if e["kind"] != "er"
    )
    if root not in graph:
        raise KeyError(root)
    if direction == "in":
        graph = graph.reverse()
    elif direction == "both":
        graph = graph.to_undirected()
    distances = nx.single_source_shortest_path_length(graph, root, cutoff=depth)
    cycles = [
        sorted(c)
        for c in nx.strongly_connected_components(
            nx.DiGraph(
                (e["source"], e["target"])
                for e in model["edges"]
                if e["kind"] in ("call", "publish", "consume")
            )
        )
        if c.intersection(distances)
        and (len(c) > 1 or any(graph.has_edge(x, x) for x in c))
    ]
    return {"distances": distances, "cycles": cycles}
