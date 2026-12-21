"""Reviewed column overrides. Original source definitions always remain available."""

import hashlib
import json
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Column(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    type: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f<>]+$")
    mandatory: bool
    keys: list[Literal["PK", "FK", "UK"]] = Field(max_length=3)


class Decision(BaseModel):
    table: str
    field: str
    fingerprint: str
    column: Column | None = None
    note: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")


class Selection(BaseModel):
    project: str = ""
    revision: int = Field(ge=1)
    table: str
    field: str


class Change(Selection):
    column: Column | None = None
    note: str = Field(default="", max_length=2000, pattern=r"^[^\x00]*$")


def signature(table, diff):
    # Ignore line offsets and unrelated columns on a rescan.
    data = [
        [
            d["service"],
            d["origin"],
            d["source"].rsplit(":", 1)[0]
            if d["source"].split(":")[-1].isdigit()
            else d["source"],
        ]
        for d in table["definitions"]
    ]
    return hashlib.sha256(
        json.dumps([data, diff["values"]], sort_keys=True).encode()
    ).hexdigest()


def locate(model, body):
    table = next(
        (n for n in model["nodes"] if n["id"] == body.table and n["kind"] == "table"),
        None,
    )
    if table:
        for diff in table.get("differences", []):
            if diff["name"] == body.field:
                return table, diff
    raise ValueError("Расхождение не найдено. Обновите карту.")


def change(model, body):
    table, diff = locate(model, body)
    # Keep the original table identity so editing or undoing a merge is reversible.
    original = diff.get("decision", {}).get("table", body.table)
    items = [
        d
        for d in model.get("schema_decisions", [])
        if (d["table"], d["field"]) != (original, body.field)
    ]
    if body.column or body.note.strip():
        items.append(
            Decision(
                table=original,
                field=body.field,
                fingerprint=signature(table, diff),
                column=body.column,
                note=body.note.strip(),
            ).model_dump()
        )
    return items


def apply_decisions(nodes, items):
    decisions = {(d["table"], d["field"]): d for d in items}
    for table in nodes.values():
        if not table.get("differences"):
            continue
        fields = {f["name"]: i for i, f in enumerate(table["fields"])}
        for diff in table["differences"]:
            name = diff["name"]
            decision = next(
                (
                    decisions[uid, name]
                    for uid in (table["id"], *table.get("aliases", []))
                    if (uid, name) in decisions
                ),
                None,
            )
            if decision:
                diff["decision"] = decision
                if decision["fingerprint"] != signature(table, diff):
                    diff["stale"] = True
                elif decision["column"]:
                    table["fields"][fields[name]] = {"name": name, **decision["column"]}


def write_decisions(files, items):
    result = files.copy()
    for i, path in enumerate(sorted(k for k in files if k.endswith("/service.yaml"))):
        if not (i == 0 and items) and "schema_decisions" not in files[path]:
            continue
        spec = yaml.safe_load(files[path])
        spec.pop("schema_decisions", None)
        if i == 0 and items:
            spec["schema_decisions"] = items
        result[path] = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
    return result
