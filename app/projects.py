"""Local project registry. Scan results are published with the project snapshot."""

import os
import subprocess
import sys
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from scanner.discovery import IGNORE
from scanner.html_status import check_page
from scanner.session import scan_project

from .format import LEGACY_VERSION, OUTPUT, versioned
from .storage import engine, projects

router = APIRouter(prefix="/api/projects")
lock = Lock()
progress_lock = Lock()
scans = {}


@contextmanager
def scan_status(token):
    if token is None:
        yield None
        return

    def report(stage, current="", done=0, total=None):
        with progress_lock:
            scans[token] = {
                "stage": stage,
                "current": current,
                "done": done,
                "total": total,
            }

    with progress_lock:
        if token in scans:
            raise HTTPException(409, "Сканирование уже запущено")
        scans[token] = None
    try:
        report("Ожидание сканирования")
        yield report
    finally:
        with progress_lock:
            scans.pop(token, None)


@router.get("/progress/{token}")
def progress(token: uuid.UUID):
    with progress_lock:
        return scans.get(token)


def scanner_home():
    return (
        Path(os.environ.get("DOCVIEWER_HOME", "~/.docviewer-scanner"))
        .expanduser()
        .resolve()
    )


info = (
    projects.c.id,
    projects.c.name,
    projects.c.folder,
    projects.c.db_schema,
    projects.c.updated,
    projects.c.revision,
    func.coalesce(
        projects.c.model["schema_version"].as_integer(), LEGACY_VERSION
    ).label("schema_version"),
)


class Project(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    folder: str = Field(min_length=1, max_length=2048)
    db_schema: str | None = Field(None, pattern=r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,80}$")


# Only the loopback desktop launcher enables native dialogs. Standalone
# servers and containers stay confined to DOCVIEWER_PROJECTS.
desktop_folders: set[Path] | None = None
picker_lock = Lock()


def enable_desktop_picker():
    global desktop_folders
    desktop_folders = {Path(row["folder"]) for row in listing()}


@router.post("/pick-folder")
def pick_folder(request: Request):
    if desktop_folders is None:
        return {"native": False}
    host = request.headers.get("host", "")
    if (
        not request.client
        or request.client.host != "127.0.0.1"
        or host.split(":")[0] not in {"127.0.0.1", "localhost"}
        or request.headers.get("origin") != f"http://{host}"
        or request.headers.get("x-docviewer-picker") != "1"
    ):
        raise HTTPException(403, "Выбор папки доступен только на этом компьютере")
    if not picker_lock.acquire(blocking=False):
        raise HTTPException(409, "Окно выбора папки уже открыто")
    try:
        # Tk must run on the main thread, including on macOS.
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "scripts.launch", "--pick"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            check=False,
        )
        if result.returncode:
            return {"native": False}
        selected = result.stdout.rstrip("\r\n")
        if not selected:
            return {"native": True, "path": None}
        path = Path(selected).resolve(strict=True)
        if not path.is_dir():
            raise HTTPException(422, "Выбранная папка недоступна")
        desktop_folders.add(path)
        return {"native": True, "path": str(path)}
    except OSError as exc:
        raise HTTPException(422, "Не удалось открыть выбранную папку") from exc
    finally:
        picker_lock.release()


def folder_path(value):
    root = (
        Path(os.environ.get("DOCVIEWER_PROJECTS", Path.home() / "Code"))
        .expanduser()
        .resolve()
    )
    path = (root / Path(value).expanduser()).resolve()
    if desktop_folders is not None and path in desktop_folders:
        root = path
    if not path.is_relative_to(root) or any(
        x.startswith(".") for x in path.relative_to(root).parts
    ):
        raise HTTPException(422, f"Выберите каталог внутри {root}")
    if not path.is_dir():
        raise HTTPException(
            422,
            f"Папка не найдена на сервере. Корневой каталог · {root} (DOCVIEWER_PROJECTS)",
        )
    return path, root


@router.get("/folders")
def folders(path: str = "."):
    current, root = folder_path(path)
    try:
        children = sorted(
            x.name
            for x in current.iterdir()
            if not x.name.startswith(".")
            and x.name not in IGNORE
            and not x.is_symlink()
            and x.is_dir()
        )
    except OSError as exc:
        raise HTTPException(403, "Нет доступа к каталогу") from exc
    return {
        "path": str(current),
        "parent": str(current.parent) if current != root else None,
        "children": children,
    }


@router.get("")
def listing():
    with engine.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(select(*info).order_by(projects.c.name)).mappings()
        ]


def get_row(pid):
    with engine.connect() as conn:
        row = (
            conn.execute(select(projects).where(projects.c.id == pid))
            .mappings()
            .first()
        )
        if not row:
            raise HTTPException(404, "Проект не найден")
        return row


@router.get("/{pid}")
def read(pid: str):
    row = get_row(pid)
    return {**versioned(row["model"]), "revision": row["revision"]}


@router.get("/{pid}/html")
def html_status(pid: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    row = get_row(pid)
    root, _ = folder_path(row["folder"])
    try:
        state, message = check_page(root, scanner_home(), row["model"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(
            422,
            "Не удалось проверить файлы проекта. Проверьте доступ и папку docviewer-output.",
        ) from exc
    return {
        "state": state,
        "message": message,
        "revision": row["revision"],
        "path": str(root / "DocViewer.html"),
    }


def scan(body, pid, revision, progress_id=None):
    root, _ = folder_path(body.folder.strip())
    name = body.name.strip()
    if not name or not body.folder.strip():
        raise HTTPException(422, "Укажите имя и папку")
    home = scanner_home()
    args = SimpleNamespace(
        profile=os.environ.get("DOCVIEWER_PROFILE") or "default",
        db_schema=body.db_schema,
        incremental=True,
        review=False,
        non_interactive=True,
        no_ai=True,
        model=None,
        base_url=None,
    )
    out = root / OUTPUT
    try:
        with (
            scan_status(progress_id) as report,
            lock,
            scan_project(
                root,
                out,
                home,
                args,
                client="web",
                revision=revision + 1,
                progress=report,
            ) as (model, files),
        ):
            store_project(name, root, body.db_schema, pid, revision, model, files)
    except (OSError, ValueError, RecursionError) as exc:
        raise HTTPException(422, "Ошибка сканирования · " + str(exc)[:280]) from exc
    return dict(id=pid, **model)


def store_project(name, root, db_schema, pid, revision, model, files):
    values = {
        "name": name,
        "folder": str(root),
        "db_schema": db_schema,
        "updated": datetime.now(UTC).isoformat(),
        "model": model,
        "files": files,
        "revision": revision + 1,
    }
    try:
        with engine.begin() as conn:
            if revision:
                result = conn.execute(
                    projects.update()
                    .where(projects.c.id == pid, projects.c.revision == revision)
                    .values(**values)
                )
                if not result.rowcount:
                    raise HTTPException(409, "Проект уже обновлён. Откройте его заново")
            else:
                conn.execute(projects.insert().values(id=pid, **values))
    except IntegrityError as exc:
        raise HTTPException(409, "Имя проекта уже занято") from exc


@router.post("")
def create(body: Project, progress_id: uuid.UUID | None = None):
    return scan(body, uuid.uuid4().hex, 0, progress_id)


@router.post("/{pid}/rescan")
def rescan(pid: str, progress_id: uuid.UUID | None = None, revision: int | None = None):
    old = get_row(pid)
    if revision is not None and revision != old["revision"]:
        raise HTTPException(409, "Проект обновлён в другом окне. Обновите страницу.")
    return scan(Project.model_validate(dict(old)), pid, old["revision"], progress_id)


@router.put("/{pid}")
def update(pid: str, body: Project, progress_id: uuid.UUID | None = None):
    return scan(body, pid, get_row(pid)["revision"], progress_id)
