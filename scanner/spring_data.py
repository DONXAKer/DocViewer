"""Translate JVM repository declarations to language-independent binding facts."""

import json
import re
from collections import defaultdict

from .common import SECRET, fact
from .enterprise import (
    annotation_args,
    declaration_mask,
    mask_literals,
)

ROOTS = {
    "JpaRepository",
    "CrudRepository",
    "ListCrudRepository",
    "PagingAndSortingRepository",
    "ListPagingAndSortingRepository",
    "ReactiveCrudRepository",
    "Repository",
}
DECLARATION = re.compile(
    r"\b(?:interface|class)\s+(\w+)\s*(?:<([^{};<>]+)>)?\s*"
    r"(?:extends|implements|:)\s*([^{};]+)\{"
)
BASE = re.compile(r"([\w.]+)\s*(?:<([^<>]+)>)?")
KOTLIN_DECLARATION = re.compile(
    r"\b(?:interface|class)\s+(\w+)\s*(?:<([^{};<>]+)>)?\s*:\s*"
    r"([\w.]+(?:\s*<[^{};<>]+>)?(?:\s*,\s*[\w.]+(?:\s*<[^{};<>]+>)?)*)"
    r"(?:\s*\{|(?=[ \t]*(?:\n|;|$)))"
)
CALL = re.compile(r"\b(\w+)\s*\.\s*(\w+)\s*\(")
READ = {
    "findAll",
    "findById",
    "findAllById",
    "findOne",
    "getOne",
    "getById",
    "getReferenceById",
    "existsById",
    "count",
    "exists",
    "findBy",
}
WRITE = {
    "save",
    "saveAll",
    "saveAndFlush",
    "saveAllAndFlush",
    "insert",
    "delete",
    "deleteById",
    "deleteAll",
    "deleteAllById",
    "deleteInBatch",
    "deleteAllInBatch",
    "deleteAllByIdInBatch",
}
DERIVED = re.compile(
    r"(find|read|get|query|search|stream|count|exists|delete|remove)(?:[A-Z]\w*?)?By[A-Z_]\w*"
)


def operation(method):
    if method in READ:
        return "read"
    if method in WRITE:
        return "write"
    derived = DERIVED.fullmatch(method)
    if derived:
        return "write" if derived[1] in {"delete", "remove"} else "read"
    return None


def query_text(raw):
    """Only decode static quoted strings. Never evaluate source expressions."""
    if raw.startswith('"""') and raw.endswith('"""') and '"""' not in raw[3:-3]:
        # Whitespace is immaterial to the static SQL/JPQL extractors.
        return raw[3:-3].strip()
    literal = r'"(?:[^"\\]|\\.)*"'
    if not re.fullmatch(rf"{literal}(?:\s*\+\s*{literal})*", raw):
        return None
    try:
        return "".join(json.loads(part) for part in re.findall(literal, raw))
    except ValueError:
        return None


def query_accesses(header, source, sql_access):
    args = annotation_args(header, re.match(r"@Query", header))
    query = query_text(args.get("value", ""))
    if not query:
        return []
    native = args.get("nativeQuery") == "true"
    items = sql_access(query, source) if native else query_models(query)
    accesses = []
    for item in items:
        name = item["name"]
        if SECRET.search(name):
            continue
        access = [name, item["op"], native]
        if access not in accesses:
            accesses.append(access)
    return accesses


def method_bindings(text, masked, decl, owner, source, sql_access):
    """Only inspect direct members. A method body overrides inherited CRUD semantics."""
    if not decl[0].endswith("{"):
        return
    start = decl.end()
    depth = 0
    for delimiter in re.compile(r"[{};]").finditer(masked, start):
        token = delimiter[0]
        if not depth:
            header = masked[start : delimiter.start()]
            query = re.search(r"@Query\b", header)
            if query or token == "{":
                method = re.search(r"(?<![@.])\b(\w+)\s*\(", header)
                if method:
                    offset = start + (query.start() if query else method.start())
                    location = source(offset)
                    yield fact(
                        "operation_binding",
                        location,
                        owner=owner,
                        method=method[1],
                        implemented=not query,
                        accesses=query_accesses(
                            text[offset : delimiter.start()], location, sql_access
                        )
                        if query
                        else [],
                    )
            if token == "}":
                break
        if token == "{":
            depth += 1
        elif token == "}":
            depth -= 1
        if not depth:
            start = delimiter.end()


def query_models(query):
    aliases = {}
    for match in re.finditer(
        r"(?i)\b(delete\s+from|update|from|join(?:\s+fetch)?)\s+([\w.]+)(?=\s+(?:as\s+)?(\w+)|\W|$)",
        re.sub(r"'(?:''|[^'])*'", " ", query),
    ):
        action, name, alias = match.groups()
        root, dot, path = name.partition(".")
        name = aliases.get(root, root) + dot + path
        if alias and alias.lower() not in {
            "join",
            "where",
            "order",
            "left",
            "right",
            "inner",
            "set",
            "on",
        }:
            aliases[alias] = name
        yield {
            "name": name,
            "op": "write"
            if action.lower().startswith(("delete", "update"))
            else "read",
        }


def query_literals(text):
    """Exclude annotation arguments when scanning for standalone SQL literals."""
    offsets = set()
    if "@Query" in text:
        masked = mask_literals(text)
        for annotation in re.finditer(r"@Query\s*\(", masked):
            depth = 1
            for token in re.compile(r"[()]").finditer(masked, annotation.end()):
                depth += 1 if token[0] == "(" else -1
                if not depth:
                    offsets.update(
                        literal.start()
                        for literal in re.compile(r'"(?:[^"\\]|\\.)*"').finditer(
                            text, annotation.end(), token.start()
                        )
                    )
                    break
    return offsets


def namespace(text):
    package = re.search(r"\bpackage\s+([\w.]+)", text)
    return package[1] + "." if package else ""


def repository_facts(text, source, sql_access, *, kotlin=False):
    masked = declaration_mask(text)
    prefix = namespace(masked)
    imports = {
        s.rsplit(".", 1)[-1]: s for s in re.findall(r"\bimport\s+([\w.]+\.\w+)", masked)
    }
    pattern = KOTLIN_DECLARATION if kotlin else DECLARATION
    for decl in pattern.finditer(masked):
        parameters = [
            item.strip().split()[0]
            for item in (decl[2] or "").split(",")
            if item.strip()
        ]
        parents = []
        for match in BASE.finditer(decl[3]):
            if match[1] == "implements":
                continue
            name = imports.get(match[1], match[1])
            args = [v.strip() for v in (match[2] or "").split(",") if v.strip()]
            parent = {"name": name, "arguments": [imports.get(v, v) for v in args]}
            if name.rsplit(".", 1)[-1] in ROOTS and (
                "." not in name or name.startswith("org.springframework.data.")
            ):
                parent["model_slot"] = 0
            parents.append(parent)
        yield fact(
            "type_binding",
            source(decl.start()),
            name=decl[1],
            qualified=prefix + decl[1],
            namespace=prefix,
            parameters=parameters,
            parents=parents,
        )

        yield from method_bindings(
            text, masked, decl, prefix + decl[1], source, sql_access
        )

    variables = defaultdict(set)
    for kind, variable in re.findall(r"\b([A-Z]\w*)\s+(\w+)\s*(?=[,;)=])", masked):
        variables[variable].add(imports.get(kind, kind))
    for variable, kind in re.findall(r"\b(\w+)\s*:\s*([A-Z]\w*)", masked):
        variables[variable].add(imports.get(kind, kind))
    for call in CALL.finditer(masked):
        variable, method = call.groups()
        op = operation(method)
        types = variables.get(variable, set())
        if len(types) > 1:
            if variable.endswith("Repository") and op:
                yield fact("model_access", source(call.start()), name="", op=op)
            continue
        receiver = next(iter(types), "")
        short = receiver.rsplit(".", 1)[-1]
        known = short.endswith("Repository") or variable.endswith("Repository")
        if not known and not receiver:
            continue
        guess = (short if short.endswith("Repository") else variable).removesuffix(
            "Repository"
        )
        yield fact(
            "model_access" if known and op else "typed_call",
            source(call.start()),
            receiver=receiver,
            namespace=prefix,
            method=method,
            name=guess,
            op=op,
        )
