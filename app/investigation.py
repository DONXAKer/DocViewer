"""Explicit source analysis with a revision-bound review step."""

from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

import httpx
import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

from scanner.common import digest, dump, save
from scanner.investigate import Explorer, index_sources, investigate
from scanner.output import edit_services
from scanner.review import ModelClient
from scanner.staged import staged

from . import projects
from .analysis_data import Report
from .analysis_jobs import LIFETIME, Paused, Queue

router = APIRouter(prefix="/api/analysis")
drafts = {}
draft_lock = Lock()


class Selection(BaseModel):
    project: str
    revision: int = Field(ge=1)
    object_id: str


class Request(Selection):
    refresh: bool = False
    full: bool = False
    description: bool = False


class Approval(Selection):
    token: UUID
    connections: list[int] = Field(default_factory=list, max_length=50)
    use_description: bool = False
    edited_description: str | None = Field(default=None, max_length=4000)


def selected(body):
    row = projects.get_row(body.project)
    if row["revision"] != body.revision:
        raise HTTPException(409, "Карта обновлена. Откройте её заново")
    node = next((n for n in row["model"]["nodes"] if n["id"] == body.object_id), None)
    if not node or node["kind"] not in {"service", "db"} or node.get("missing"):
        raise HTTPException(422, "Выберите сервис или БД с исходниками")
    if (
        isinstance(body, Request)
        and body.description
        and (not body.full or node["kind"] != "service")
    ):
        raise HTTPException(422, "Для описания нужен полный анализ сервиса")
    return row, projects.folder_path(row["folder"])[0]


def validate(raw, explorer):
    known = {n["id"] for n in explorer.model["nodes"] if not n.get("missing")}
    pairs = {(e["source"], e["target"]) for e in explorer.edges}
    report = Report.model_validate(raw)
    verified = []
    for proposal in report.connections:
        pair = proposal.source, proposal.target
        if (
            explorer.uid not in pair
            or not set(pair) <= known
            or pair[0] == pair[1]
            or pair in pairs
            or proposal.evidence not in explorer.seen
        ):
            continue
        pairs.add(pair)
        verified.append(proposal)
    report.connections = verified
    return report


@router.post("/preview")
def preview(body: Request, progress_id: UUID | None = None):
    with projects.scan_status(progress_id) as progress:
        try:
            return perform(body, progress)
        except Paused as exc:
            raise HTTPException(409, str(exc)) from exc


def perform(body, progress):
    row, root = selected(body)
    home = projects.scanner_home()
    try:
        if progress:
            progress("Индексирую исходники", body.object_id)
        client = ModelClient(home, [])
        index = index_sources(root, row["model"], body.object_id, progress)
        explorer = Explorer(index, row["model"], body.object_id)
        runner = staged if body.full else investigate
        raw, reused, steps, path = runner(
            client,
            home / "projects" / digest(str(root)),
            explorer,
            progress,
            body.refresh,
            **({"description": True} if body.description else {}),
        )
        report = validate(raw, explorer)
        if not body.full:
            report.traces = []
            report.coverage = {}
        report.model = client.config.model
        report.fingerprint = digest(index)
        data = report.model_dump()
        if path and client.config.cache_responses:
            save(path, dump(data))
        token = uuid4()
        with draft_lock:
            now = monotonic()
            for key in list(drafts):
                if drafts[key][0] < now:
                    del drafts[key]
            if len(drafts) >= 64:
                del drafts[next(iter(drafts))]
            drafts[token] = (
                now + LIFETIME,
                body.project,
                body.revision,
                body.object_id,
                data,
                body.description,
            )
        return {
            "excerpts": {
                ref: index[path][1][int(number) - 1]
                for ref in set(report.sources)
                | {c.evidence for c in report.connections}
                for path, number in [ref.rsplit(":", 1)]
            },
            "token": token,
            "report": data,
            "steps": steps,
            "reused": reused,
            "files": explorer.covered_files
            if body.full
            else len({ref.rsplit(":", 1)[0] for ref in explorer.seen}),
            "indexed": len(index),
        }
    except httpx.TimeoutException as exc:
        raise HTTPException(
            504, "Модель не ответила вовремя. Проверьте DOCVIEWER_AI_TIMEOUT"
        ) from exc
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            502,
            f"Ошибка API модели · HTTP {exc.response.status_code}. Проверьте имя модели и /v1",
        ) from exc
    except (httpx.HTTPError, OSError) as exc:
        raise HTTPException(
            503, "Проверьте доступ к файлам и подключение к локальному API Ollama"
        ) from exc
    except (
        ValidationError,
        KeyError,
        AttributeError,
        TypeError,
        IndexError,
        yaml.YAMLError,
    ) as exc:
        raise HTTPException(
            502, "Проверьте настройки и формат ответа модели. Требуется JSON отчёта"
        ) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:240]) from exc


def revoke(token):
    with draft_lock:
        drafts.pop(token, None)


jobs = Queue(perform, revoke)


@router.post("/jobs", status_code=202)
def start(body: Request):
    selected(body)
    return jobs.submit(body)


router.get("/jobs")(jobs.listing)
router.get("/jobs/{job_id}")(jobs.get)
router.delete("/jobs/{job_id}")(jobs.remove)


@router.post("/apply")
def apply(body: Approval):
    with draft_lock:
        draft = drafts.get(body.token)
    if (
        not draft
        or draft[0] < monotonic()
        or draft[1:4] != (body.project, body.revision, body.object_id)
    ):
        raise HTTPException(409, "Черновик устарел. Повторите анализ")
    uid = body.object_id
    report = draft[4].copy()
    if any(i < 0 or i >= len(report["connections"]) for i in body.connections):
        raise HTTPException(422, "Неизвестная связь")
    with projects.lock:
        row, root = selected(body)
        edits = {}
        if draft[5]:
            if body.connections:
                raise HTTPException(422, "В черновике описания нет связей")
            value = (
                body.edited_description
                if body.edited_description is not None
                else report["summary"]
            )
            if not value.strip() or "\x00" in value:
                raise HTTPException(422, "Укажите корректное описание")
            edits[uid[8:]] = {"description": value.strip()}
            reports = None
        else:
            reports = row["model"].get("analyses", {}).copy()
            previous = reports.get(uid, {}).get("connections", [])
            report["connections"] = previous + [
                v
                for i, v in enumerate(report["connections"])
                if i in body.connections and v not in previous
            ]
            reports[uid] = report
            if body.use_description and uid.startswith("service:"):
                edits[uid[8:]] = {"description": report["summary"]}
        try:
            if (
                digest(index_sources(root, row["model"], uid, None))
                != report["fingerprint"]
            ):
                raise HTTPException(409, "Исходники изменились. Повторите анализ")
            with edit_services(root, row, edits, reports_update=reports) as (
                model,
                files,
            ):
                projects.store_project(
                    row["name"],
                    root,
                    row["db_schema"],
                    body.project,
                    body.revision,
                    model,
                    files,
                )
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)[:240]) from exc
    with draft_lock:
        drafts.pop(body.token, None)
    jobs.applied(body.token)
    return model
