"""Shared web/CLI output writer."""

import os
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import networkx as nx

from app.catalog import LIMIT, catalog, merge, unpack
from app.definitions import difference_report
from app.export import import_archive, offline
from app.format import (
    LEGACY_VERSION,
    MARKDOWN_HEADER,
    OUTPUT,
    VERSION,
    manifest,
    require_version,
    tag_files,
)

from .common import digest, dump, load, yml
from .notes import apply_notes, manual_changes, read_notes


@contextmanager
def publication_lock(out):
    # The output directory is replaced. Lock a stable sibling and never unlink
    # it, so all processes (including CLI and web workers) lock the same inode.
    path = out.parent / f".docviewer-{digest(out.name.casefold())[:16]}.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError) as exc:
            raise ValueError(
                f"{out} — другое сканирование сохраняет результат. Повторите позже"
            ) from exc
        yield
    finally:
        os.close(fd)


def check_output(out, root):
    if out.parent.is_dir():
        with publication_lock(out):
            _check_output(out, root)


def _check_output(out, root):
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise ValueError(f"{out} — требуется отдельная папка без символьных ссылок")
    if out.exists() and any(out.iterdir()):
        if (out / ".docviewer-scan").is_symlink():
            raise ValueError("Маркер результата не должен быть ссылкой")
        marker = load(out / ".docviewer-scan")
        existing = {}
        if not isinstance(marker, dict):
            raise ValueError("Повреждён маркер результата")
        require_version(marker.get("schema_version", LEGACY_VERSION), out)
        if marker.get("root") != digest(str(root)) and not (
            out == root / OUTPUT and marker.get("root")
        ):
            raise ValueError("Выберите свободную папку --output для этого проекта")
        for p in out.rglob("*"):
            if p.is_symlink():
                raise ValueError("Обнаружена ссылка внутри результата")
            if p.name == ".DS_Store":
                continue
            if p.is_file() and p != out / ".docviewer-scan":
                existing[p.relative_to(out).as_posix()] = digest(p.read_bytes().hex())
        if existing != marker.get("files"):
            return manual_changes(out, marker.get("files"), existing)
    return {}


@contextmanager
def destinations(root, out, folders, *, editing=False):
    """Lock the parent and its managed children before reading overrides."""
    out.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        locks.enter_context(publication_lock(out))
        original = _check_output(out, root)
        pending = {sid: fields.copy() for sid, fields in original.items()}
        notes = read_notes(out)
        children = {}
        if out == root / OUTPUT:
            for uid, relative in folders.items():
                if relative == ".":
                    continue
                folder = root / relative
                if (
                    folder.resolve() != folder
                    or not folder.is_relative_to(root)
                    or not folder.is_dir()
                ):
                    raise ValueError(f"Недоступен каталог приложения {relative}")
                children.setdefault(folder, set()).add(uid[8:])
        for folder, ids in list(children.items()):
            child = folder / OUTPUT
            locks.enter_context(publication_lock(child))
            if child.is_symlink() or (child / ".docviewer-scan").is_symlink():
                raise ValueError(f"{child} — ссылка вместо папки результата")
            if child.exists() and (not child.is_dir() or any(child.iterdir())):
                marker = load(child / ".docviewer-scan")
                if (
                    not isinstance(marker, dict)
                    or marker.get("workspace") != folder.relative_to(root).as_posix()
                ):
                    # Independently published projects keep their own revision and files.
                    del children[folder]
                    continue
            local = _check_output(child, folder)
            for sid, fields in local.items():
                if sid not in ids:
                    raise ValueError(f"{child} — изменён отсутствующий сервис {sid}")
                for key, value in fields.items():
                    target = pending.setdefault(sid, {})
                    if key in target and target[key] != value:
                        raise ValueError(
                            f"Разные ручные правки {sid}.{key} в общей и вложенной папках"
                        )
                    target[key] = value
            for sid, fields in read_notes(child).items():
                if sid in ids:
                    for key, value in fields.items():
                        notes.setdefault(sid, {}).setdefault(key, value)
            children[folder] = (ids, local)
        if editing and pending:
            raise ValueError(
                "Сначала перечитайте проект, чтобы применить ручные правки YAML"
            )
        for sid, fields in pending.items():
            notes.setdefault(sid, {}).update(fields)
        yield notes, children, original


@contextmanager
def publish(out, files, evidence, review, warnings, root, revision=1, progress=None):
    """Keep the previous output available for rollback through the caller's commit."""
    folders = {
        "service:" + e["service"]: e["value"] for e in evidence if e["kind"] == "folder"
    }
    with (
        destinations(root, out, folders) as (notes, children, pending),
        _publish(
            out,
            apply_notes(files, notes),
            evidence,
            review,
            warnings,
            root,
            revision,
            notes,
            children,
            pending,
            progress,
        ) as result,
    ):
        yield result


@contextmanager
def edit_services(root, row, edits):
    """Update a published snapshot without scanning unrelated source changes."""
    out = root / OUTPUT
    with destinations(root, out, row["model"].get("folders", {}), editing=True) as (
        notes,
        children,
        pending,
    ):
        if load(out / "architecture.json") != row["model"]:
            raise ValueError("Снимок на диске изменился. Перечитайте проект")
        for sid, fields in edits.items():
            notes.setdefault(sid, {}).update(fields)
        files = apply_notes(row["files"], edits)
        archive = import_archive(files)
        unpack([("viewer-import.zip", archive)])
        model = {**row["model"], "revision": row["revision"] + 1}
        model["nodes"] = [
            {**node, **edits.get(node["id"][8:], {})}
            if node["kind"] == "service"
            else node
            for node in model["nodes"]
        ]
        reports = {
            name: (out / name).read_text(encoding="utf-8")
            for name in ("evidence.json", "unresolved.yaml", "scan-report.md")
        }
        with _write_all(
            out, root, model, files, archive, notes, reports, children, pending
        ):
            yield model, files


@contextmanager
def _publish(
    out,
    files,
    evidence,
    review,
    warnings,
    root,
    revision,
    notes,
    children,
    pending,
    progress,
):
    files = tag_files(files)
    archive = import_archive(files)
    if len(archive) > LIMIT:
        raise ValueError("ZIP превышает 8 МиБ. Сканируйте отдельные приложения")
    docs = merge({}, unpack([("viewer-import.zip", archive)]))
    model = dict(revision=revision, **catalog(docs))
    model["folders"] = {
        "service:" + e["service"]: e["value"] for e in evidence if e["kind"] == "folder"
    }
    model["warnings"].extend(sorted(set(warnings)))
    if review.pending:
        model["warnings"].append(
            f"Требуют уточнения в терминале · {len(review.pending)}"
        )
    warnings = list(set(model["warnings"]))
    graph = nx.DiGraph()
    readers = {}
    for e in model["edges"]:
        if e["kind"] in ("call", "consume", "publish"):
            graph.add_edge(e["source"], e["target"])
        if e["kind"] == "access":
            readers.setdefault(e["target"], set()).add(e["source"])
        if e["kind"] == "publish" and not any(
            x["source"] == e["target"] and x["kind"] == "consume"
            for x in model["edges"]
        ):
            warnings.append("Не обнаружен потребитель " + e["target"])
    for cycle in nx.strongly_connected_components(graph):
        if len(cycle) > 1:
            warnings.append("Цикл взаимодействий · " + ", ".join(sorted(cycle)))
    for table, users in readers.items():
        if len(users) > 1:
            warnings.append("Общая таблица " + table + " · " + ", ".join(sorted(users)))
    summary = f"Сервисов {len(docs)} · объектов {len(model['nodes'])} · связей {len(model['edges'])} · вопросов {len(review.pending)} · сохранённых решений применено {review.reused}"
    report = (
        MARKDOWN_HEADER
        + "\n# DocViewer Scanner\n\n"
        + summary
        + "\n\n## Замечания\n\n"
        + "\n".join("- " + x for x in sorted(set(warnings)))
        + "\n"
    )
    differences = [n for n in model["nodes"] if n.get("differences")]
    if differences:
        report += "\n## Расхождения схем\n\n"
        for table in differences:
            report += "\n".join(difference_report(table)) + "\n"
    reports = {
        "evidence.json": dump({"schema_version": VERSION, "evidence": evidence}),
        "unresolved.yaml": yml(
            {"schema_version": VERSION, "unresolved": review.pending}
        ),
        "scan-report.md": report,
    }
    with _write_all(
        out, root, model, files, archive, notes, reports, children, pending, progress
    ):
        yield model, files
    print(summary)
    print(f"Замечаний {len(set(warnings))} · {out}/scan-report.md")


@contextmanager
def _write_all(
    out, root, model, files, archive, notes, reports, children, pending, progress=None
):
    with ExitStack() as stack:
        for i, (folder, (ids, local)) in enumerate(children.items()):
            relative = folder.relative_to(root).as_posix()
            if progress:
                progress("Сохранение проектов", relative, i, len(children) + 1)
            subset = {k: v for k, v in files.items() if k.split("/", 1)[0] in ids}
            selected = {"service:" + sid for sid in ids}
            # Retain inbound calls and shared messaging channels in the local view.
            edges = [
                e
                for e in model["edges"]
                if selected.intersection((e["source"], e["target"]))
            ]
            peers = {v for e in edges for v in (e["source"], e["target"])}
            keep = (
                selected
                | peers
                | {n["id"] for n in model["nodes"] if n.get("db") in peers}
            )
            for edge in model["edges"]:
                if edge["kind"] in {"publish", "consume"} and any(
                    x in peers and x.startswith(("queue:", "topic:"))
                    for x in (edge["source"], edge["target"])
                ):
                    keep.update((edge["source"], edge["target"]))
            snapshot = {
                **model,
                "nodes": [n for n in model["nodes"] if n["id"] in keep],
                "edges": [
                    e
                    for e in model["edges"]
                    if e["source"] in keep and e["target"] in keep
                ],
                "folders": {uid: "." for uid in selected},
                "warnings": [],
            }
            subset_notes = {sid: notes[sid] for sid in ids if sid in notes}
            stack.enter_context(
                _write(
                    folder / OUTPUT,
                    folder,
                    snapshot,
                    subset,
                    import_archive(subset),
                    subset_notes,
                    {},
                    local,
                    relative,
                )
            )
        if progress:
            progress("Сохранение проектов", out.name, len(children), len(children) + 1)
        stack.enter_context(
            _write(out, root, model, files, archive, notes, reports, pending)
        )
        yield


@contextmanager
def _write(out, root, model, files, archive, notes, reports, pending, workspace=None):
    if len(archive) > LIMIT:
        raise ValueError("ZIP превышает 8 МиБ. Сканируйте отдельные приложения")
    with tempfile.TemporaryDirectory(
        dir=out.parent, prefix=".docviewer-stage-"
    ) as temp:
        staging = Path(temp) / "result"
        for path, text in files.items():
            dest = staging / "services" / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf8")
        (staging / "manifest.json").write_text(manifest(), encoding="utf8")
        (staging / "viewer-import.zip").write_bytes(archive)
        extras = {
            "DocViewer.html": offline(model),
            "architecture.json": dump(model),
            "service-notes.json": dump({"schema_version": VERSION, "services": notes}),
            **reports,
        }
        for name, value in extras.items():
            (staging / name).write_text(value, encoding="utf8")
        paths = {
            p.relative_to(staging).as_posix(): digest(p.read_bytes().hex())
            for p in staging.rglob("*")
            if p.is_file()
        }
        (staging / ".docviewer-scan").write_text(
            dump(
                {
                    "schema_version": VERSION,
                    "root": digest(str(root)),
                    "files": paths,
                    "workspace": workspace,
                }
            ),
            encoding="utf-8",
        )
        if _check_output(out, root) != pending:
            raise ValueError(f"{out} — файлы изменены во время сохранения")
        previous = Path(temp) / "previous"
        if out.exists():
            out.rename(previous)
        try:
            staging.rename(out)
            yield
        except BaseException:
            if not staging.exists() and out.exists():
                out.rename(staging)
            if previous.exists():
                previous.rename(out)
            raise
