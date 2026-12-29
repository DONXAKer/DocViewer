import ast
import re
from collections import defaultdict
from pathlib import Path

import yaml

from app.internals import edge_key

from .code import LANGS, mask
from .common import digest, slug

DECL = re.compile(
    r"(?m)^\s*(?:(?:public|static|private|internal|protected|override|final|export|async|suspend|open|abstract)\s+)*(?:(?:def|function|fun)\s+(\w+)|(?:[\w<>.?\[\],]+\s+)?(\w+)\s*\(([^;{}]*)\)\s*(?:throws[^{]+)?\{|(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>)"
)
CLASS = re.compile(r"\b(?:class|interface)\s+(\w+)")
TYPE_DECL = re.compile(r"\b(?:class|interface)\s+(\w+)([^{]*)\{")
CALL = re.compile(r"\b(?:(\w+)\.)?(\w+)\s*\(")
TECHNICAL = {
    "api",
    "app",
    "application",
    "config",
    "configuration",
    "controller",
    "controllers",
    "adapters",
    "infrastructure",
    "messaging",
    "repository",
    "repositories",
    "resources",
    "routes",
    "shared",
    "common",
    "util",
    "utils",
}
ROOT_PARTS = {
    "src",
    "main",
    "java",
    "kotlin",
    "javascript",
    "typescript",
    "lib",
    "app",
    "source",
}
EXECUTION_KINDS = {"integration", "endpoint", "schedule", "telegram", "topic", "queue", "access", "model_access", "cache", "call", "file", "cli", "websocket"}


def local_id(prefix, value):
    return prefix + ":" + slug(value)[:100] + "-" + digest(value)[:10]


def source_path(path):
    return path.as_posix()


def source_line(fact):
    return int(fact["source"].rsplit(":", 1)[1])


def braces(text, start):
    depth = 0
    quote = ""
    escaped = False
    for pos in range(start, len(text)):
        char = text[pos]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in "'\"`":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return pos + 1
    return len(text)


def symbol_path(path, service_path):
    try:
        relative = path.relative_to(service_path)
    except ValueError:
        relative = path
    parts = list(relative.with_suffix("").parts)
    while parts and parts[0].lower() in ROOT_PARTS:
        parts.pop(0)
    return ".".join(parts) or path.stem


def python_definitions(path, text, service_path):
    tree = ast.parse(text)
    base = symbol_path(path, service_path)
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
    definitions = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = [node.name]
        parent = parents.get(node)
        class_name = ""
        while parent:
            if isinstance(parent, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                names.append(parent.name)
                if isinstance(parent, ast.ClassDef):
                    class_name = parent.name
            parent = parents.get(parent)
        qualname = base + "." + ".".join(reversed(names))
        args = [*node.args.posonlyargs, *node.args.args]
        if args and args[0].arg in {"self", "cls"}:
            args = args[1:]
        required = len(args) - len(node.args.defaults)
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        definitions.append(
            {
                "name": node.name,
                "symbol": qualname,
                "class": class_name,
                "file": path,
                "line": node.lineno,
                "start": start,
                "end": node.end_lineno or node.lineno,
                "min_args": required,
                "max_args": len(args) if not node.args.vararg else 999,
                "status": "code",
            }
        )
    return definitions, tree


def text_definitions(path, text, service_path):
    masked = mask(text, path.suffix)
    base = symbol_path(path, service_path)
    classes = []
    for match in CLASS.finditer(masked):
        opening = masked.find("{", match.end())
        if opening >= 0:
            classes.append((match.start(), braces(masked, opening), match[1]))
    definitions = []
    for match in DECL.finditer(masked):
        name = match[1] or match[2] or match[4]
        if not name or name in {"if", "for", "while", "switch", "catch", "with"}:
            continue
        params = match[3] if match[3] is not None else match[5] or ""
        args = [part.strip() for part in params.split(",") if part.strip()]
        opening = (
            match.end() - 1
            if match.end() and masked[match.end() - 1] == "{"
            else masked.find("{", match.end())
        )
        if opening < 0:
            continue
        end = braces(masked, opening)
        class_name = next(
            (item[2] for item in reversed(classes) if item[0] < match.start() < item[1]),
            "",
        )
        signature = ",".join(
            re.sub(r"=.*$", "", part).strip() for part in args
        )
        qualname = base + "." + (class_name + "." if class_name else "") + name
        line = masked.count("\n", 0, match.start()) + 1
        start = line
        lines = masked.splitlines()
        while start > 1 and lines[start - 2].lstrip().startswith("@"):
            start -= 1
        definitions.append(
            {
                "name": name,
                "symbol": qualname + "(" + signature + ")",
                "class": class_name,
                "file": path,
                "line": line,
                "start": start,
                "end": masked.count("\n", 0, end) + 1,
                "min_args": len(args),
                "max_args": len(args),
                "status": "code",
            }
        )
    return definitions, masked


def definition_index(group, service_path):
    definitions = []
    parsed = {}
    for path, text in group.items():
        try:
            if path.suffix == ".py":
                found, tree = python_definitions(path, text, service_path)
                parsed[path] = tree
            elif path.suffix in LANGS:
                found, tree = text_definitions(path, text, service_path)
                parsed[path] = tree
            else:
                continue
            definitions.extend(found)
        except (SyntaxError, ValueError, RecursionError):
            continue
    return definitions, parsed


def by_file(definitions):
    index = defaultdict(list)
    for item in definitions:
        index[item["file"]].append(item)
    return index


def operation_for(definitions, path, line):
    candidates = [
        item
        for item in definitions[path]
        if item["start"] <= line <= item["end"]
    ]
    return min(candidates, key=lambda item: item["end"] - item["start"], default=None)


def receiver_types(path, text):
    types = {}
    for match in re.finditer(
        r"\b(?:final\s+)?([A-Z]\w*)\s+(\w+)\s*(?:=|\)|;)|\b(\w+)\s*=\s*new\s+([A-Z]\w*)",
        text,
    ):
        if match[1]:
            types[match[2]] = match[1]
        else:
            types[match[3]] = match[4]
    return types


def call_sites(path, text, tree, suffix):
    if suffix == ".py":
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Name):
                receiver, name = "", node.func.id
            elif isinstance(node.func, ast.Attribute):
                receiver, name = ast.unparse(node.func.value), node.func.attr
            else:
                continue
            yield node.lineno, receiver, name, len(node.args) + len(node.keywords)
        return
    types = receiver_types(path, text)
    for match in CALL.finditer(text):
        name = match[2]
        if name in {"if", "for", "while", "switch", "catch", "with", "return"}:
            continue
        receiver = match[1] or ""
        if receiver in types:
            receiver = types[receiver]
        close = text.find(")", match.end())
        arguments = text[match.end() : close] if close >= 0 else ""
        argc = 0 if not arguments.strip() else arguments.count(",") + 1
        yield text.count("\n", 0, match.start()) + 1, receiver, name, argc


def class_parents(group):
    result = {}
    for text in group.values():
        for match in TYPE_DECL.finditer(text):
            declaration = re.sub(r"<[^<>]*>", "", match[2])
            parents = []
            extends = re.search(r"\bextends\s+([\w.]+)", declaration)
            if extends:
                parents.append(extends[1].rsplit(".", 1)[-1])
            implements = re.search(r"\bimplements\s+(.+)$", declaration)
            if implements:
                parents.extend(
                    value.strip().rsplit(".", 1)[-1]
                    for value in implements[1].split(",")
                    if value.strip()
                )
            result[match[1]] = parents
    return result


def split_arguments(text):
    result, start, depth = [], 0, 0
    for index, char in enumerate(text):
        if char in "(<[":
            depth += 1
        elif char in ")>]" and depth:
            depth -= 1
        elif char == "," and not depth:
            result.append(text[start:index].strip())
            start = index + 1
    result.append(text[start:].strip())
    return result


def dynamic_table_writes(definitions, group, edges, contexts, outputs, dbschema):
    operations = {item["id"]: item for item in definitions}
    by_class = defaultdict(list)
    for definition in definitions:
        by_class[definition["class"], definition["name"]].append(definition)
    hierarchy = class_parents(group)

    def body(operation):
        lines = group[operation["file"]].splitlines()
        return "\n".join(lines[operation["start"] - 1 : operation["end"]])

    def table_value(expression, operation, implementation, seen=None):
        seen = set() if seen is None else seen
        expression = expression.strip()
        literal = re.fullmatch(r"[\"']([\w.-]+)[\"']", expression)
        if literal:
            return literal[1]
        call = re.fullmatch(r"(?:\w+\.)?(\w+)\s*\(.*\)", expression, re.DOTALL)
        if call:
            name = call[1]
            candidates = by_class[implementation, name]
            if not candidates:
                candidates = [
                    item
                    for parent in hierarchy.get(implementation, [])
                    for item in by_class[parent, name]
                ]
            if len(candidates) == 1 and candidates[0]["id"] not in seen:
                target = candidates[0]
                seen.add(target["id"])
                returned = re.search(r"\breturn\s+([^;]+);", body(target))
                if returned:
                    return table_value(returned[1], target, implementation, seen)
            return None
        if re.fullmatch(r"\w+", expression):
            assigned = re.search(rf"\b{re.escape(expression)}\s*=\s*([^;]+);", body(operation))
            if assigned:
                return table_value(assigned[1], operation, implementation, seen)
        return None

    def add_write(operation, implementation, origin, visited):
        key = operation["id"], implementation, origin
        if key in visited:
            return
        visited.add(key)
        text = body(operation)
        for match in re.finditer(
            r"\bqueryDSL\s*\.\s*(insertOrUpdate|update|updateDeleted)\s*\(([^;]+)\)",
            text,
            re.DOTALL,
        ):
            args = split_arguments(match[2])
            position = 0 if match[1] == "insertOrUpdate" and len(args) == 2 else 1
            if len(args) <= position:
                continue
            table = table_value(args[position], operation, implementation)
            if not table:
                continue
            full = dbschema.full(table)
            output = next(
                (item for item in outputs if item["kind"] == "database" and item["name"] == full),
                None,
            )
            if not output:
                namespace, table_name = full.rsplit(".", 1)
                output = {
                    "id": local_id("out", "database::" + full),
                    "kind": "database",
                    "name": full,
                    "database": "",
                    "schema": namespace,
                    "table": table_name,
                    "resource": "",
                    "evidence": [],
                }
                outputs.append(output)
            evidence = f"{source_path(operation['file'])}:{operation['start'] + text.count(chr(10), 0, match.start())}"
            if evidence not in output["evidence"]:
                output["evidence"].append(evidence)
            edges.append(
                {
                    "from": origin,
                    "to": output["id"],
                    "type": "writes",
                    "status": "code",
                    "evidence": [evidence],
                }
            )
        for edge in edges:
            target = operations.get(edge["to"])
            if (
                edge["from"] == operation["id"]
                and edge["type"] == "calls"
                and target
                and target["file"] == operation["file"]
                and target["class"] == operation["class"]
            ):
                add_write(target, implementation, origin, visited)

    visited = set()
    for (source, target), implementations in contexts.items():
        for implementation in implementations:
            if target in operations:
                add_write(operations[target], implementation, source, visited)


def resolve_calls(definitions, parsed, group, outputs=None, dbschema=None):
    by_name = defaultdict(list)
    by_class = defaultdict(list)
    for definition in definitions:
        by_name[definition["name"]].append(definition)
        by_class[definition["class"], definition["name"]].append(definition)
    locations = by_file(definitions)
    hierarchy = class_parents(group)

    def inherited(class_name, name, seen=None):
        seen = set() if seen is None else seen
        if class_name in seen:
            return []
        seen.add(class_name)
        direct = by_class[class_name, name]
        if direct:
            return direct
        return [
            item
            for parent in hierarchy.get(class_name, [])
            for item in inherited(parent, name, seen)
        ]

    children = defaultdict(list)
    for child, parents in hierarchy.items():
        for parent in parents:
            children[parent].append(child)

    def implementations(receiver, name):
        methods = [
            (item, class_name)
            for class_name in children[receiver]
            for item in inherited(class_name, name)
        ]
        return list({(item["id"], class_name): (item, class_name) for item, class_name in methods}.values())

    edges = []
    contexts = defaultdict(set)
    for path, tree in parsed.items():
        text = group[path]
        for line, receiver, name, argc in call_sites(path, text, tree, path.suffix):
            source = operation_for(locations, path, line)
            if not source:
                continue
            candidates = by_name[name]
            virtual = []
            status = "inferred"
            if receiver in {"self", "this", "cls"} and source["class"]:
                candidates = by_class[source["class"], name]
                status = "code"
            elif receiver and receiver[0].isupper():
                candidates = by_class[receiver, name] or inherited(receiver, name)
                if not candidates:
                    virtual = implementations(receiver, name)
                    candidates = [item for item, _ in virtual]
                status = "code"
            elif receiver:
                continue
            else:
                local = [item for item in candidates if item["file"] == path]
                class_local = by_class[source["class"], name] if source["class"] else []
                if class_local:
                    candidates = class_local
                    status = "code"
                elif len(local) == 1:
                    candidates = local
                    status = "code"
                elif local:
                    candidates = local
            compatible = [
                item for item in candidates if item["min_args"] <= argc <= item["max_args"]
            ]
            if path.suffix != ".py" and not compatible:
                compatible = candidates
            if not compatible:
                continue
            if len(compatible) == 1:
                target = compatible[0]
                if target is source:
                    continue
                if receiver and receiver[0].isupper():
                    classes = [class_name for item, class_name in virtual if item is target]
                    contexts[source["id"], target["id"]].update(classes or [receiver])
                edges.append(
                    {
                        "from": source["id"],
                        "to": target["id"],
                        "type": "calls",
                        "status": status,
                        "evidence": [f"{source_path(path)}:{line}"],
                    }
                )
            else:
                edges.append(
                    {
                        "from": source["id"],
                        "to": "",
                        "type": "calls",
                        "status": "unresolved",
                        "candidates": sorted(item["id"] for item in compatible),
                        "reason": "Несколько реализаций с совместимой сигнатурой",
                        "evidence": [f"{source_path(path)}:{line}"],
                    }
                )
    if outputs is not None and dbschema is not None:
        dynamic_table_writes(definitions, group, edges, contexts, outputs, dbschema)
    return edges


def module_parts(path, service_path, build_roots, common):
    try:
        relative = path.relative_to(service_path)
    except ValueError:
        relative = path
    build = ""
    for root in build_roots:
        if root == "." or str(relative).startswith(root.rstrip("/") + "/"):
            build = "" if root == "." else root
            break
    parts = list(relative.parts[:-1])
    while parts and parts[0].lower() in ROOT_PARTS:
        parts.pop(0)
    if build and parts and parts[0] == build:
        parts.pop(0)
    while common and parts and parts[0] == common[0]:
        parts.pop(0)
        common = common[1:]
    functional = next((part for part in parts if part.lower() not in TECHNICAL), "shared")
    layer = next(
        (
            part.lower()
            for part in reversed(parts)
            if part.lower() in {"controller", "controllers", "repository", "repositories", "service", "services", "messaging", "adapters", "cli"}
        ),
        "",
    )
    return build, functional, layer


def assign_modules(definitions, group, service_path):
    markers = {"pom.xml", "build.gradle", "build.gradle.kts", "package.json", "pyproject.toml", "setup.py", "setup.cfg"}
    roots = sorted(
        (
            path.parent.relative_to(service_path).as_posix()
            for path in group
            if path.name in markers and path.parent != service_path
        ),
        key=len,
        reverse=True,
    )
    packages = []
    for definition in definitions:
        try:
            parts = definition["file"].relative_to(service_path).parts[:-1]
        except ValueError:
            parts = definition["file"].parts[:-1]
        packages.append([p for p in parts if p.lower() not in ROOT_PARTS])
    common = []
    if packages:
        for values in zip(*packages):
            if len(set(values)) != 1 or values[0].lower() in TECHNICAL:
                break
            common.append(values[0])
    modules = {}
    domains = {}
    for index, definition in enumerate(definitions):
        build, functional, layer = module_parts(
            definition["file"], service_path, roots, common.copy()
        )
        shared = any(
            part.lower() in {"shared", "common", "util", "utils"}
            for part in packages[index]
        )
        key = (build + "/" if build else "") + functional
        module_id = local_id("module", key)
        domain_id = None if shared else local_id("domain", key)
        technical = shared or functional.lower() in TECHNICAL
        if module_id not in modules:
            modules[module_id] = {
                "id": module_id,
                "name": functional.replace("_", " ").replace("-", " ").title(),
                "paths": [(build + "/" if build else "") + functional + "/"],
                "kind": "shared" if shared else "technical" if technical else "functional",
                "status": "inferred",
                "evidence": [],
            }
            if domain_id:
                modules[module_id]["domain"] = domain_id
                domains[domain_id] = {
                    "id": domain_id,
                    "name": modules[module_id]["name"],
                    "status": "inferred",
                }
        definition["module"] = module_id
        definition["layer"] = layer
        definition["technical"] = technical
    return list(domains.values()), list(modules.values())


def add_output(outputs, kind, identity, **values):
    uid = local_id("out", kind + ":" + identity)
    outputs.setdefault(uid, {"id": uid, "kind": kind, **values})
    return uid


def fact_edges(facts, definitions, spec, dbschema):
    inputs = {}
    outputs = {}
    edges = []
    locations = by_file(definitions)
    databases = {}
    for database in spec.get("databases", []):
        for table in database.get("tables", []):
            full = database.get("schema", "public") + "." + table["name"]
            databases[full] = database["id"]
    for fact in facts:
        if fact["kind"] not in EXECUTION_KINDS:
            continue
        path = Path(fact["source"].split(":", 1)[0])
        line = source_line(fact)
        operation = operation_for(locations, path, line)
        source = operation["id"] if operation else None
        kind = fact["kind"]
        edge_type = ""
        status = "code"
        candidates = []
        if kind == "endpoint":
            identity = fact["value"]
            role = "webhook" if re.search(r"(?i)callback|webhook", identity) else "http"
            uid = inputs.setdefault(
                local_id("in", role + ":" + identity),
                {
                    "id": local_id("in", role + ":" + identity),
                    "kind": role,
                    "name": identity,
                    "endpoint": identity,
                    "technical": bool(re.search(r"(?i)(?:GET|POST) /(?:health|status|metrics)\b", identity)),
                    "evidence": [],
                },
            )["id"]
            edge_type = "handles"
        elif kind == "schedule":
            identity = fact["name"] + " " + fact["schedule"]
            uid = local_id("in", "schedule:" + identity)
            inputs[uid] = {
                "id": uid,
                "kind": "schedule",
                "name": fact["name"],
                "endpoint": fact["schedule"],
                "evidence": [],
            }
            edge_type = "handles"
        elif kind == "cli":
            identity = fact.get("value", "main")
            uid = local_id("in", "cli:" + identity)
            inputs[uid] = {"id": uid, "kind": "cli", "name": identity, "evidence": []}
            edge_type = "handles"
        elif kind in {"topic", "queue"} and fact.get("op") == "consume":
            channel = fact.get("channel", fact["target"])
            broker = fact.get("broker", "")
            identity = kind + ":" + broker + ":" + channel
            uid = local_id("in", identity)
            inputs[uid] = {
                "id": uid,
                "kind": kind,
                "name": channel,
                "endpoint": channel,
                "broker": broker,
                kind: channel,
                "evidence": [],
            }
            edge_type = "handles"
        elif kind == "telegram" and fact.get("direction") == "in":
            uid = local_id("in", "telegram:input")
            inputs[uid] = {
                "id": uid,
                "kind": "telegram",
                "name": fact["value"],
                "evidence": [],
            }
            edge_type = "handles"
        elif kind == "websocket" and fact.get("op") == "consume":
            identity = fact.get("value", "message")
            uid = local_id("in", "websocket:" + identity)
            inputs[uid] = {"id": uid, "kind": "websocket", "name": identity, "evidence": []}
            edge_type = "handles"
        elif kind == "file" and fact.get("op") == "watch":
            identity = fact.get("path", "watch")
            uid = local_id("in", "file:" + identity)
            inputs[uid] = {"id": uid, "kind": "file", "name": identity, "evidence": []}
            edge_type = "handles"
        else:
            access = fact.get("op") if kind in {"access", "model_access", "cache", "file"} else None
            if kind in {"access", "model_access"}:
                full = fact.get("table")
                if not full:
                    name = fact["name"] if kind == "access" else None
                    if not name:
                        continue
                    full = dbschema.full(name)
                database = databases.get(full, "")
                namespace, table = full.rsplit(".", 1)
                identity = "database:" + database + ":" + full
                uid = add_output(
                    outputs,
                    "database",
                    identity,
                    name=full,
                    database=database,
                    schema=namespace,
                    table=table,
                    resource="table:" + database + ":" + namespace + ":" + table if database else "",
                    evidence=[],
                )
                edge_type = "reads" if access == "read" else "writes"
            elif kind == "cache":
                cache = fact.get("cache_id", "")
                uid = add_output(
                    outputs,
                    "cache",
                    "cache:" + cache,
                    name=cache or "Redis",
                    cache=cache,
                    resource="cache:" + cache if cache else "",
                    access=access,
                    evidence=[],
                )
                edge_type = "reads" if access == "read" else "writes"
            elif kind in {"topic", "queue"}:
                channel = fact.get("channel", fact["target"])
                broker = fact.get("broker", "")
                identity = kind + ":" + broker + ":" + channel
                uid = add_output(
                    outputs,
                    kind,
                    identity,
                    name=channel,
                    broker=broker,
                    **{kind: channel},
                    resource=f"{kind}:{broker}:{channel}" if broker else "",
                    evidence=[],
                )
                edge_type = "publishes"
            elif kind == "integration":
                identity = fact["resource"] + ":" + fact["value"]
                uid = add_output(outputs, "external", identity, name=fact["protocol"] + " " + fact["value"], resource="external:" + fact["resource"], evidence=[])
                edge_type = "calls"
            elif kind == "telegram":
                uid = add_output(outputs, "telegram", "telegram:output", name=fact["value"], evidence=[])
                edge_type = "calls"
            elif kind == "websocket":
                identity = fact.get("value", "message")
                uid = add_output(outputs, "websocket", identity, name=identity, evidence=[])
                edge_type = "calls"
            elif kind == "file":
                identity = fact.get("path", "file")
                uid = add_output(outputs, "file", identity + ":" + str(access), name=identity, path=identity, access=access, evidence=[])
                edge_type = "reads" if access == "read" else "writes"
            elif kind == "call":
                resource = fact.get("internal_resource", "")
                identity = resource + ":" + fact.get("method", "HTTP") + ":" + fact.get("route", fact["target"])
                uid = add_output(
                    outputs,
                    "http",
                    identity,
                    name=fact.get("method", "HTTP") + " " + fact.get("route", fact["target"]),
                    endpoint=fact.get("method", "HTTP") + " " + fact.get("route", ""),
                    resource=resource,
                    evidence=[],
                )
                edge_type = "calls"
            else:
                continue
        evidence = fact["source"]
        container = inputs if uid in inputs else outputs
        description = fact.get("description", "")
        if description and not container[uid].get("description"):
            container[uid]["description"] = description
        if evidence not in container[uid]["evidence"]:
            container[uid]["evidence"].append(evidence)
        if source:
            edge = {
                "from": uid if edge_type == "handles" else source,
                "to": source if edge_type == "handles" else uid,
                "type": edge_type,
                "status": status,
                "evidence": [evidence],
            }
            if candidates:
                edge["candidates"] = candidates
            edges.append(edge)
    return list(inputs.values()), list(outputs.values()), edges


def http_responses(group, definitions, inputs, edges):
    operations = {item["id"]: item for item in definitions}
    http_inputs = {item["id"]: item for item in inputs if item["kind"] in {"http", "webhook"}}
    outputs = []
    result = []
    seen = set()
    for edge in edges:
        if edge["type"] != "handles" or edge["from"] not in http_inputs:
            continue
        operation = operations.get(edge["to"])
        if not operation:
            continue
        lines = group[operation["file"]].splitlines()
        match = next(
            (
                (number, lines[number - 1])
                for number in range(operation["start"], min(operation["end"], len(lines)) + 1)
                if re.match(r"^\s*return\b", lines[number - 1])
            ),
            None,
        )
        if not match:
            continue
        number, _ = match
        input_node = http_inputs[edge["from"]]
        uid = local_id("out", "http-response:" + input_node["endpoint"])
        if uid not in seen:
            outputs.append(
                {
                    "id": uid,
                    "kind": "http_response",
                    "name": "Ответ " + input_node["endpoint"],
                    "endpoint": input_node["endpoint"],
                    "evidence": [f"{source_path(operation['file'])}:{number}"],
                }
            )
            seen.add(uid)
        result.append(
            {
                "from": operation["id"],
                "to": uid,
                "type": "returns",
                "status": "code",
                "evidence": [f"{source_path(operation['file'])}:{number}"],
            }
        )
    return outputs, result


def build_internals(group, service_path, facts, spec, dbschema):
    definitions, parsed = definition_index(group, service_path)
    domains, modules = assign_modules(definitions, group, service_path)
    operation_ids = set()
    for definition in definitions:
        symbol = definition["symbol"]
        definition["id"] = local_id("op", symbol)
        if definition["id"] in operation_ids:
            location = f"{source_path(definition['file'])}:{definition['line']}"
            definition["id"] = local_id("op", symbol + "@" + location)
        operation_ids.add(definition["id"])
        definition["evidence"] = [f"{source_path(definition['file'])}:{definition['line']}"]
    operations = [
        {
            "id": item["id"],
            "module": item["module"],
            "name": item["name"],
            "symbol": (
                item["symbol"]
                if len(item["symbol"]) <= 400
                else item["symbol"][:399] + "…"
            ),
            "layer": item["layer"],
            "kind": "technical" if item["technical"] else "business",
            "evidence": item["evidence"],
        }
        for item in definitions
    ]
    inputs, outputs, edges = fact_edges(facts, definitions, spec, dbschema)
    responses, returns = http_responses(group, definitions, inputs, edges)
    outputs.extend(responses)
    edges.extend(returns)
    edges.extend(resolve_calls(definitions, parsed, group, outputs, dbschema))
    unique = {}
    for edge in edges:
        key = edge_key(edge)
        if key in unique:
            evidence = unique[key].setdefault("evidence", [])
            for ref in edge.get("evidence", []):
                if ref not in evidence:
                    evidence.append(ref)
        else:
            unique[key] = edge
    internals = {
        "internals_version": 1,
        "domains": domains,
        "modules": modules,
        "inputs": inputs,
        "operations": operations,
        "outputs": outputs,
        "edges": list(unique.values()),
    }
    if any(internals[key] for key in ("inputs", "operations", "outputs")):
        spec["schema_version"] = 2
        spec["internals"] = internals


def restore_internals(files, old, notes=None):
    previous = {
        node["id"]: node.get("internals")
        for node in old.get("nodes", [])
        if node["kind"] == "service" and node.get("internals")
    }
    for sid, fields in (notes or {}).items():
        if fields.get("internals"):
            previous["service:" + sid] = fields["internals"]
    if not previous:
        return files
    updated = files.copy()
    for path, text in files.items():
        if not path.endswith("/service.yaml"):
            continue
        sid = "service:" + path.split("/", 1)[0]
        old = previous.get(sid)
        if not old or not (
            old.get("rules")
            or any(item.get("status") == "manual" for key in ("domains", "modules", "operations", "edges") for item in old.get(key, []))
            or any(item.get("description") for item in old.get("operations", []))
        ):
            continue
        spec = yaml.safe_load(text) or {}
        current = spec.get("internals") or {
            "internals_version": 1,
            "domains": [],
            "modules": [],
            "inputs": [],
            "operations": [],
            "outputs": [],
            "edges": [],
        }
        merge_manual(current, old)
        spec["schema_version"] = 2
        spec["internals"] = current
        updated[path] = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
    return updated


def merge_manual(current, old):
    modules = {item["id"]: item for item in current["modules"]}
    domains = {item["id"]: item for item in current["domains"]}
    operations = {item["id"]: item for item in current["operations"]}
    nodes = {
        item["id"]: item
        for key in ("inputs", "operations", "outputs")
        for item in current[key]
    }
    old_edges = {edge_key(edge): edge for edge in old.get("edges", [])}
    edges = {edge_key(edge): edge for edge in current["edges"]}
    conflicts = []
    rules = old.get("rules", [])
    for domain in old.get("domains", []):
        if domain.get("status") == "manual":
            domains.setdefault(domain["id"], domain)
    for module in old.get("modules", []):
        if module.get("status") != "manual":
            continue
        paths = module.get("paths", [])
        matched = [
            op
            for op in operations.values()
            if any(
                any(ref.rsplit(":", 1)[0].startswith(path) for ref in op.get("evidence", []))
                for path in paths
            )
        ]
        assigned = [op for op in operations.values() if op.get("module") == module["id"]]
        if matched or assigned:
            modules[module["id"]] = {**modules.get(module["id"], {}), **module, "missing": False}
            for operation in matched:
                operation["module"] = module["id"]
                operation["status"] = "manual"
        else:
            modules[module["id"]] = {**module, "missing": True}
            conflicts.append(
                {
                    "kind": "module",
                    "target": module["id"],
                    "reason": "Модуль или его пути удалены; решение не перенесено автоматически",
                }
            )
    prior = {item["id"]: item for item in old.get("operations", [])}
    for operation in operations.values():
        old_operation = prior.get(operation["id"])
        if (
            old_operation
            and old_operation.get("status") == "manual"
            and old_operation.get("module") in modules
        ):
            operation["module"] = old_operation["module"]
            operation["status"] = "manual"
        if old_operation and old_operation.get("description"):
            operation["description"] = old_operation["description"]
    for key, edge in old_edges.items():
        if edge.get("status") != "manual":
            continue
        if edge["from"] in nodes and edge.get("to") in nodes:
            edges[key] = edge
        else:
            conflicts.append(
                {
                    "kind": "edge",
                    "target": key,
                    "reason": "Цель ручного перехода удалена; требуется проверка",
                }
            )
    for rule in rules:
        key = rule["target"]
        if rule["kind"] == "edge" and rule["action"] == "reject":
            edges.pop(key, None)
        elif rule["kind"] == "edge" and rule["action"] == "confirm" and key in old_edges:
            edge = old_edges[key]
            if edge["from"] in nodes and edge.get("to") in nodes:
                edges[key] = {**edge, "status": "manual"}
        elif rule["kind"] == "module" and rule.get("paths"):
            module = modules.get(rule["target"])
            if module:
                for operation in operations.values():
                    if any(
                        any(ref.rsplit(":", 1)[0].startswith(path) for ref in operation.get("evidence", []))
                        for path in rule["paths"]
                    ):
                        operation["module"] = module["id"]
                        operation["status"] = "manual"
        elif rule["kind"] == "domain" and rule["target"] in modules:
            modules[rule["target"]]["domain"] = rule.get("domain")
    manual_modules = [module for module in modules.values() if module.get("status") == "manual"]
    for operation in operations.values():
        owners = [
            module["id"]
            for module in manual_modules
            if any(
                any(ref.rsplit(":", 1)[0].startswith(path) for ref in operation.get("evidence", []))
                for path in module.get("paths", [])
            )
        ]
        if len(owners) > 1:
            operation["module"] = None
            operation["status"] = "unresolved"
            conflicts.append(
                {
                    "kind": "module",
                    "target": operation["id"],
                    "reason": "Несколько ручных модулей содержат путь операции",
                    "candidates": sorted(owners),
                }
            )
    unique_conflicts = {}
    for conflict in conflicts:
        key = conflict["kind"], conflict["target"]
        unique_conflicts[key] = conflict
    current["domains"] = list(domains.values())
    current["modules"] = list(modules.values())
    current["edges"] = list(edges.values())
    current["rules"] = rules
    current["conflicts"] = list(unique_conflicts.values())
