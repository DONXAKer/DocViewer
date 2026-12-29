"""Resolve storage accesses from service-local type and operation facts."""

from collections import defaultdict


class Bindings:
    def __init__(self, facts):
        self.types = defaultdict(list)
        self.models = defaultdict(set)
        self.operations = defaultdict(list)
        self.properties = defaultdict(set)
        for row in facts:
            kind = row["kind"]
            if kind == "orm":
                for key in {row["model"], row.get("qualified"), row.get("alias")} - {
                    None
                }:
                    self.models[key.casefold()].add(row["name"])
                    for link in row.get("links", []):
                        self.properties[key.casefold(), link["prop"]].add(
                            link["target"]
                        )
            elif kind == "type_binding":
                for key in {row["name"], row.get("qualified")} - {None}:
                    self.types[key].append(row)
            elif kind == "operation_binding":
                self.operations[row["owner"], row["method"]].append(row)

    def scoped(self, name, context):
        if "." not in name:
            qualified = context.get("namespace", "") + name
            if qualified in self.types or qualified.casefold() in self.models:
                return qualified
        return name

    def targets(self, receiver, method, args=(), seen=frozenset()):
        if receiver in seen or len(seen) >= 64:
            return set()
        declarations = self.types.get(receiver, [])
        if len(declarations) != 1:
            return set()
        decl = declarations[0]
        bindings = dict(zip(decl["parameters"], args, strict=False))
        overrides = self.operations.get((decl["qualified"], method), [])
        if overrides:
            return {
                (
                    "implemented" if override.get("implemented") else "operation",
                    tuple(sorted(tuple(item) for item in override["accesses"])),
                )
                for override in overrides
            }
        result = set()
        for parent in decl["parents"]:
            values = tuple(
                bindings[arg] if arg in bindings else self.scoped(arg, decl)
                for arg in parent["arguments"]
            )
            if "model_slot" in parent:
                slot = parent["model_slot"]
                if slot < len(values) and values[slot] not in decl["parameters"]:
                    result.add(("model", values[slot]))
            else:
                result.update(
                    self.targets(
                        self.scoped(parent["name"], decl),
                        method,
                        values,
                        seen | {receiver},
                    )
                )
        return result

    def resolve(self, row):
        if row["kind"] not in {"model_access", "typed_call"}:
            yield row
            return
        receiver = self.scoped(row.get("receiver", ""), row)
        name = row["name"]
        if receiver and receiver in self.types:
            targets = self.targets(receiver, row["method"])
            if len(targets) != 1:
                if row["kind"] == "model_access" or targets:
                    yield {**row, "kind": "model_access"}
                return
            kind, target = next(iter(targets))
            if kind == "implemented":
                return
            if kind == "operation":
                if not target:
                    yield {**row, "kind": "model_access"}
                    return
                for resource, op, physical in target:
                    yield from self.access(row, resource, op, physical)
                return
            if not row.get("op"):
                return
            name = target
        elif row["kind"] == "typed_call":
            return
        yield from self.access(row, name, row["op"], False)

    def access(self, row, name, op, physical):
        if (
            not physical
            and "." in name
            and name.casefold() not in self.models
            and name.split(".", 1)[0].casefold() in self.models
        ):
            name, *steps = name.split(".")
            for prop in steps:
                options = self.properties.get((name.casefold(), prop), set())
                if len(options) != 1:
                    yield {
                        **row,
                        "kind": "model_access",
                        "name": name + "." + prop,
                        "op": op,
                    }
                    return
                name = next(iter(options))
        tables = {name} if physical else self.models.get(name.casefold(), set())
        if len(tables) == 1:
            yield {**row, "kind": "access", "name": next(iter(tables)), "op": op}
        else:
            yield {**row, "kind": "model_access", "name": name, "op": op}


def resolve_accesses(facts):
    bindings = Bindings(facts)
    return [
        resolved
        for row in facts
        if row["kind"] not in {"type_binding", "operation_binding"}
        for resolved in bindings.resolve(row)
    ]
