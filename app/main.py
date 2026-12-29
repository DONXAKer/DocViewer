import difflib
import json
import secrets
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import FastAPI, Form, HTTPException, Query, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import internal_editor, investigation, projects, schema_choices, service_editor
from .analysis_data import artifacts
from .build_info import LOADED, installed
from .catalog import LIMIT, catalog, explore, merge, unpack
from .export import (
    DIST,
    ROOT,
    import_archive,
    markdown,
    modular,
    offline,
    scope,
    zipped,
)
from .format import LEGACY_VERSION, VERSION, manifest, tag_files, versioned
from .importers.v1 import Service
from .importers.v2 import Service as ServiceV2
from .object_merge import MergeRequest
from .storage import engine, latest, previews, versions

app = FastAPI(title="DocViewer")
app.include_router(projects.router)
app.include_router(investigation.router)
app.include_router(internal_editor.router)


@app.middleware("http")
async def format_version(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["X-DocViewer-Schema-Version"] = str(VERSION)
    if request.url.path in {"/", "/index.html", "/app.js", "/index.css", "/api/status"}:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/status")
def status():
    return {"running": LOADED, "installed": installed()}


def changes(old, new):
    result = {}
    for key, files in new.items():
        prior = old.get(key, {})
        if prior == files:
            continue
        result[key] = "\n".join(
            line
            for name in sorted(files.keys() | prior.keys())
            for line in difflib.unified_diff(
                prior.get(name, "").splitlines(),
                files.get(name, "").splitlines(),
                fromfile=name,
                tofile=name,
                lineterm="",
            )
        )
    return result


@app.get("/api/import/v1/schema")
def service_schema():
    return Service.model_json_schema(by_alias=True)


@app.get("/api/import/v2/schema")
def service_schema_v2():
    return ServiceV2.model_json_schema(by_alias=True)


@app.post("/api/import/v2/preview")
@app.post("/api/import/v1/preview")
@app.post("/api/import/preview")
def preview(files: list[UploadFile], target: str = Form("")):
    uploads = []
    remaining = LIMIT
    for f in files:
        data = f.file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise HTTPException(413, "Превышен лимит 8 МБ")
        uploads.append((f.filename, data))
    with engine.begin() as conn:
        old = latest(conn)
        try:
            docs = merge(old["docs"], unpack(uploads), target)
            model = catalog(docs)
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, str(exc)) from exc
        diff = changes(old["docs"], docs)
        token = secrets.token_urlsafe(24)
        conn.execute(previews.delete().where(previews.c.expires < time.time()))
        if diff:
            conn.execute(
                previews.insert().values(
                    token=token,
                    base=old["revision"],
                    docs=docs,
                    changes=diff,
                    model=model,
                    expires=int(time.time()) + 1800,
                )
            )
        return {
            "schema_version": model["schema_version"],
            "token": token if diff else None,
            "changes": diff,
            "warnings": model["warnings"],
        }


class Apply(BaseModel):
    token: str


@app.post("/api/import/v2/apply")
@app.post("/api/import/v1/apply")
@app.post("/api/import/apply")
def apply(body: Apply):
    with engine.begin() as conn:
        row = (
            conn.execute(select(previews).where(previews.c.token == body.token))
            .mappings()
            .first()
        )
        if (
            not row
            or row["expires"] < time.time()
            or row["base"] != latest(conn)["revision"]
        ):
            raise HTTPException(409, "Обновите предварительный просмотр")
        revision = row["base"] + 1
        try:
            conn.execute(
                versions.insert().values(
                    revision=revision,
                    created=datetime.now(UTC).isoformat(),
                    docs=row["docs"],
                    model=row["model"],
                    changes=row["changes"],
                )
            )
        except IntegrityError as exc:
            raise HTTPException(409, "Карта обновлена, повторите импорт") from exc
        conn.execute(previews.delete().where(previews.c.base <= row["base"]))
        return {"revision": revision}


@app.get("/api/history")
def history():
    v = versions.c
    with engine.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(
                select(
                    v.revision,
                    v.created,
                    v.changes,
                    func.coalesce(
                        v.model["schema_version"].as_integer(), LEGACY_VERSION
                    ).label("schema_version"),
                ).order_by(v.revision.desc())
            ).mappings()
        ]


def snapshot(revision=None):
    with engine.connect() as conn:
        if revision is None:
            return latest(conn)
        row = (
            conn.execute(select(versions).where(versions.c.revision == revision))
            .mappings()
            .first()
        )
        if not row:
            raise HTTPException(404, "Версия не найдена")
        return row


@app.get("/api/catalog")
def get_catalog(revision: int | None = None):
    row = snapshot(revision)
    return dict(revision=row["revision"], **versioned(row["model"]))


@app.post("/api/services/describe")
def describe_service(body: service_editor.Selection):
    row = projects.get_row(body.project) if body.project else snapshot()
    return service_editor.describe(row, body)


@app.post("/api/schema/suggest")
def suggest_schema(body: schema_choices.Selection):
    row = projects.get_row(body.project) if body.project else snapshot()
    try:
        return service_editor.suggest_column(row, body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.patch("/api/schema")
def edit_schema(body: schema_choices.Change):
    try:
        if body.project:
            return service_editor.save_project(body)
        return service_editor.save_catalog(body, engine, changes)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:280]) from exc


@app.post("/api/objects/merge")
def merge_objects(body: MergeRequest):
    try:
        if body.project:
            return service_editor.save_project(body)
        return service_editor.save_catalog(body, engine, changes)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:280]) from exc


@app.patch("/api/services")
def edit_service(body: service_editor.Edit):
    if body.project:
        return service_editor.save_project(body)
    return service_editor.save_catalog(body, engine, changes)


@app.get("/api/search")
def search(q: str):
    return [
        n
        for n in get_catalog()["nodes"]
        if q.casefold() in json.dumps(n, ensure_ascii=False).casefold()
    ]


@app.get("/api/graph")
def graph(
    root: str,
    direction: Literal["both", "in", "out"] = "both",
    depth: int = Query(2, ge=1, le=20),
):
    try:
        return explore(get_catalog(), root, direction, depth)
    except KeyError:
        raise HTTPException(404, "Объект не найден")


@app.get("/api/er")
def er(db: str):
    model = get_catalog()
    tables = [n for n in model["nodes"] if n.get("db") == db]
    ids = {t["id"] for t in tables}
    return {
        "tables": tables,
        "edges": [e for e in model["edges"] if e["target"] in ids],
    }


def download(data, filename, mime="application/zip"):
    return Response(
        data,
        media_type=mime,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/demo")
def demo():
    return dict(
        revision=0, **catalog(merge({}, unpack([("demo.zip", example("demo").body)])))
    )


@app.get("/api/export/{fmt}")
def export(
    fmt: Literal["html", "modular", "json", "markdown", "zip", "project"],
    service: str = "",
    project: str = "",
    revision: int | None = None,
    schema_version: int | None = None,
):
    if schema_version is not None and schema_version not in (1, 2):
        raise HTTPException(422, "Поддерживается schema_version 1 или 2")
    try:
        if fmt in ("zip", "project"):
            if not project:
                raise HTTPException(422, "Укажите проект")
            row = projects.get_row(project)
            if revision is not None and row["revision"] != revision:
                raise HTTPException(409, "Обновите проект")
            version = schema_version or row["model"].get("schema_version", LEGACY_VERSION)
            archive = import_archive(row["files"], version)
            if fmt == "zip":
                return download(archive, "viewer-import.zip")
            model = versioned(row["model"])
            if version == LEGACY_VERSION:
                model = {
                    **model,
                    "schema_version": LEGACY_VERSION,
                    "nodes": [
                        {key: value for key, value in node.items() if key != "internals"}
                        for node in model["nodes"]
                    ],
                }
            return download(
                zipped(
                    {
                        "manifest.json": manifest(version),
                        "DocViewer.html": offline(model),
                        "architecture.json": json.dumps(
                            model, ensure_ascii=False, indent=2
                        ),
                        "viewer-import.zip": archive,
                        **artifacts(model),
                        **{
                            "services/" + path: text
                            for path, text in tag_files(row["files"], version).items()
                        },
                    }
                ),
                "DocViewer-project.zip",
            )
        if project:
            data = projects.read(project)
            if revision and data["revision"] != revision:
                raise HTTPException(409, "Обновите проект")
        else:
            data = demo() if revision == 0 else get_catalog(revision)
        model = scope(data, service)
        if schema_version == LEGACY_VERSION:
            model = {
                **model,
                "schema_version": LEGACY_VERSION,
                "nodes": [
                    {key: value for key, value in node.items() if key != "internals"}
                    for node in model["nodes"]
                ],
            }
    except KeyError:
        raise HTTPException(404, "Сервис не найден")
    if fmt == "modular":
        return download(zipped(modular(model)), "DocViewer-offline.zip")
    if fmt == "html":
        return download(offline(model), "architecture.html", "text/html")
    if fmt == "markdown":
        return download(markdown(model), "architecture.zip")
    return download(
        json.dumps(model, ensure_ascii=False, indent=2),
        "architecture.json",
        "application/json",
    )


@app.get("/api/examples/{name}")
def example(name: Literal["demo", "template"]):
    folder = ROOT / "examples" / name
    return download(
        import_archive(
            {
                p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
                for p in folder.rglob("*")
                if p.is_file()
            }
        ),
        name + ".zip",
    )


app.mount("/", StaticFiles(directory=DIST, html=True, check_dir=False))
