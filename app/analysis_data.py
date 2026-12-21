"""Portable, approved reports. Raw source and unapproved proposals stay out of exports."""

import json
import re
from typing import Annotated

import yaml
from pydantic import BaseModel, Field

from .format import MARKDOWN_HEADER, VERSION

Text = Annotated[str, Field(min_length=1, max_length=1500)]
Section = Annotated[list[Text], Field(max_length=60)]
SECTIONS = {
    "processes": "Бизнес-процессы",
    "inputs": "Входящие взаимодействия",
    "outputs": "Исходящие взаимодействия",
    "storage": "Хранилища",
    "jobs": "Фоновые задачи",
    "sources": "Источники",
}


class Proposal(BaseModel):
    source: Text
    target: Text
    label: Text
    evidence: Text


class Report(BaseModel):
    summary: str = Field(min_length=1, max_length=4000)
    sources: Section = Field(min_length=1)
    processes: Section = []
    inputs: Section = []
    outputs: Section = []
    storage: Section = []
    jobs: Section = []
    connections: list[Proposal] = Field(default_factory=list, max_length=50)
    coverage: dict[str, int] = {}
    traces: list[Text] = []
    model: str = ""
    fingerprint: str = ""


def with_reports(files, reports):
    if not reports and not any(
        "ai_reports" in v for k, v in files.items() if k.endswith("/service.yaml")
    ):
        return files
    updated = files.copy()
    paths = sorted(k for k in files if k.endswith("/service.yaml"))
    if not paths:
        raise ValueError("Нет сервиса для сохранения анализа")
    by_path = {}
    for uid, report in reports.items():
        name = uid.removeprefix("service:") + "/service.yaml"
        by_path.setdefault(name if name in paths else paths[0], {})[uid] = report
    for path in paths:
        if path not in by_path and "ai_reports" not in files[path]:
            continue
        spec = yaml.safe_load(files[path])
        spec.pop("ai_reports", None)
        if path in by_path:
            spec["ai_reports"] = by_path[path]
        updated[path] = yaml.safe_dump(spec, allow_unicode=True, sort_keys=False)
    return updated


def attach_reports(nodes, links, reports):
    aliases = {key: n["id"] for n in nodes.values() for key in n.get("aliases", [])}
    pairs = {(e["source"], e["target"]) for e in links}
    for uid, report in reports.items():
        if uid in nodes:
            nodes[uid]["analysis"] = report
        for connection in report["connections"]:
            a, b = (
                aliases.get(k, k) for k in (connection["source"], connection["target"])
            )
            if (
                uid not in (connection["source"], connection["target"])
                or a not in nodes
                or b not in nodes
                or a == b
                or (a, b) in pairs
            ):
                continue
            links.append(
                {
                    "source": a,
                    "target": b,
                    "kind": "confirmed",
                    "label": connection["label"],
                    "description": "Подтверждено · " + connection["evidence"],
                }
            )
            pairs.add((a, b))


def report_text(report):
    content = [report["summary"]]
    for key, title in SECTIONS.items():
        if report[key]:
            content.extend(["", "## " + title, *["- " + v for v in report[key]]])
    if report.get("traces"):
        content.extend(["", "## Точки входа", *["- " + v for v in report["traces"]]])
    return "\n".join(content)


def artifacts(model):
    result = {}
    for uid, report in model.get("analyses", {}).items():
        if not re.fullmatch(r"(?:db|service):[a-zA-Z0-9_][a-zA-Z0-9_.-]*", uid):
            continue
        folder = (
            ("services/" if uid.startswith("service:") else "databases/")
            + uid.split(":", 1)[1]
            + "/"
        )
        result[folder + "ai-analysis.json"] = json.dumps(
            {"schema_version": VERSION, **report}, ensure_ascii=False, indent=2
        )
        result[folder + "business-processes.md"] = (
            MARKDOWN_HEADER + "\n\n" + report_text(report) + "\n"
        )
        result[folder + "ai-connections.yaml"] = yaml.safe_dump(
            {"schema_version": VERSION, "connections": report["connections"]},
            allow_unicode=True,
        )
    return result
