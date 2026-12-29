"""Shared web/CLI output writer."""

import os
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath

import networkx as nx

from app.analysis_data import artifacts, with_reports
from app.catalog import LIMIT, catalog
from app.definitions import difference_report
from app.export import html_build, import_archive, modular, offline
from app.format import (
    LEGACY_VERSION,
    MARKDOWN_HEADER,
    OUTPUT,
    VERSION,
    manifest,
    require_version,
    tag_files,
)
from app.importers import validated_bundle
from app.object_merge import write_rules
from app.schema_choices import write_decisions

from .common import digest, dump, load, yml
from .history import history
from .internals import restore_internals
from .notes import apply_notes, manual_changes, read_notes


def generated_catalog(files):
    """Validate local documents once, without an upload ZIP round trip."""
    documents = {}
    for name, text in files.items():
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or path in documents
            or "\\" in name
            or ":" in name
            or "\x00" in text
            or path.suffix.lower() not in {".yaml", ".yml", ".md", ".puml"}
        ):
            raise ValueError(f"Недопустимый файл проекта {name}")
        documents[path] = text
    docs, services = validated_bundle({}, documents, local=True)
    return catalog(docs, validated=services)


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
        # A missing generated page is recoverable. Keep protecting edited files.
        expected = marker.get("files")
        if isinstance(expected, dict) and "DocViewer.html" not in existing:
            expected.pop("DocViewer.html", None)
        if existing != expected:
            return manual_changes(out, expected, existing)
    return {}


@contextmanager
def destinations(root, out, folders, *, editing=False, inspect_only=False):
    """Share publication checks with read-only HTML status probes."""
    if not inspect_only:
        out.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        if not inspect_only:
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
                if inspect_only and not folder.exists() and not folder.is_symlink():
                    # Removed services are detected by the input stamp.
                    continue
                if (
                    folder.resolve() != folder
                    or not folder.is_relative_to(root)
                    or not folder.is_dir()
                ):
                    raise ValueError(f"Недоступен каталог приложения {relative}")
                children.setdefault(folder, set()).add(uid[8:])
        for folder, ids in list(children.items()):
            child = folder / OUTPUT
            if not inspect_only:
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


def restore_annotations(out, files, notes=None):
    old = load(out / "architecture.json")
    files = restore_internals(files, old, notes)
    files = write_decisions(files, old.get("schema_decisions", []))
    return with_reports(
        write_rules(files, old.get("object_merges", [])), old.get("analyses", {})
    )


@contextmanager
def publish(
    out, files, evidence, review, warnings, root, revision=1, progress=None, stamp=None
):
    """Keep the previous output available for rollback through the caller's commit."""
    folders = {
        "service:" + e["service"]: e["value"] for e in evidence if e["kind"] == "folder"
    }
    with (
        destinations(root, out, folders) as (notes, children, pending),
        _publish(
            out,
            restore_annotations(
                out,
                apply_notes(
                    files,
                    {
                        sid: {
                            key: value
                            for key, value in fields.items()
                            if key not in {"internals", "schema_version"}
                        }
                        for sid, fields in notes.items()
                    },
                ),
                notes,
            ),
            evidence,
            review,
            warnings,
            root,
            revision,
            notes,
            children,
            pending,
            progress,
            stamp,
        ) as result,
    ):
        yield result


@contextmanager
def edit_services(root, row, edits, rules=None, reports_update=None, decisions=None):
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
        if rules is not None:
            files = write_rules(files, rules)
        if decisions is not None:
            files = write_decisions(files, decisions)
        if reports_update is not None:
            files = with_reports(files, reports_update)
        archive = import_archive(files)
        model = {
            **generated_catalog(files),
            "revision": row["revision"] + 1,
            "folders": row["model"].get("folders", {}),
        }
        model["warnings"].extend(
            w
            for w in row["model"]["warnings"]
            if not w.startswith(
                ("Нет описания ", "Расхождения схем ·", "Объединение отложено ·")
            )
            and w not in model["warnings"]
        )
        reports = {
            name: (out / name).read_text(encoding="utf-8")
            for name in ("evidence.json", "unresolved.yaml", "scan-report.md")
        }
        if decisions is not None:
            base = reports["scan-report.md"].split("\n## Расхождения схем\n", 1)[0]
            reports["scan-report.md"] = (
                base
                + "\n## Расхождения схем\n\n"
                + "".join(
                    "\n".join(difference_report(n)) + "\n"
                    for n in model["nodes"]
                    if n.get("differences")
                )
            )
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
    stamp,
):
    files = tag_files(files)
    archive = import_archive(files)
    model = dict(revision=revision, **generated_catalog(files))
    if (
        len(files) > 500
        or len(archive) > LIMIT
        or sum(len(s.encode()) for s in files.values()) + len(manifest().encode())
        > LIMIT
    ):
        warnings.append(
            "Проект превышает лимит общего импорта. Открывайте локальную карту или импортируйте сервисы по отдельности."
        )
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
    count = sum(k.endswith("/service.yaml") for k in files)
    summary = f"Сервисов {count} · объектов {len(model['nodes'])} · связей {len(model['edges'])} · вопросов {len(review.pending)} · сохранённых решений применено {review.reused}"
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
        out,
        root,
        model,
        files,
        archive,
        notes,
        reports,
        children,
        pending,
        progress,
        stamp,
    ):
        yield model, files
    print(summary)
    print(f"Замечаний {len(set(warnings))} · {out}/scan-report.md")


@contextmanager
def _write_all(
    out,
    root,
    model,
    files,
    archive,
    notes,
    reports,
    children,
    pending,
    progress=None,
    stamp=None,
):
    with ExitStack() as stack:
        for i, (folder, (ids, local)) in enumerate(children.items()):
            relative = folder.relative_to(root).as_posix()
            if progress:
                progress("Сохранение проектов", relative, i, len(children) + 1)
            subset = {k: v for k, v in files.items() if k.split("/", 1)[0] in ids}
            selected = {"service:" + sid for sid in ids}
            selected.update(
                n["id"]
                for n in model["nodes"]
                if selected.intersection(n.get("aliases", []))
            )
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
                "folders": {"service:" + sid: "." for sid in ids},
                "warnings": [],
            }
            local_ids = keep | {
                alias for n in snapshot["nodes"] for alias in n.get("aliases", [])
            }
            if model.get("object_merges"):
                # Include only rules belonging to this part of the workspace.
                rules = [
                    pair for pair in model["object_merges"] if set(pair) <= local_ids
                ]
                subset = write_rules(subset, rules)
                if rules:
                    snapshot["object_merges"] = rules
                else:
                    snapshot.pop("object_merges")
            if model.get("schema_decisions"):
                local_decisions = [
                    d for d in model["schema_decisions"] if d["table"] in local_ids
                ]
                snapshot["schema_decisions"] = local_decisions
                subset = write_decisions(subset, local_decisions)
            if model.get("analyses"):
                local_reports = {
                    k: r for k, r in model["analyses"].items() if k in keep
                }
                snapshot["analyses"] = local_reports
                subset = with_reports(subset, local_reports)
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
            _write(
                out, root, model, files, archive, notes, reports, pending, stamp=stamp
            )
        )
        yield


@contextmanager
def _write(
    out,
    root,
    model,
    files,
    archive,
    notes,
    reports,
    pending,
    workspace=None,
    stamp=None,
):
    with tempfile.TemporaryDirectory(
        dir=out.parent, prefix=".docviewer-stage-"
    ) as temp:
        staging = Path(temp) / "result"
        for path, text in files.items():
            dest = staging / "services" / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf8")
        (staging / "manifest.json").write_text(
            manifest(model.get("schema_version", LEGACY_VERSION)), encoding="utf8"
        )
        (staging / "viewer-import.zip").write_bytes(archive)
        extras = {
            "DocViewer.html": offline(model),
            "architecture.json": dump(model),
            "service-notes.json": dump({"schema_version": VERSION, "services": notes}),
            **artifacts(model),
            **reports,
        }
        if workspace is None:
            extras["changes.json"] = dump(history(out, model))
            extras.update({"offline/" + k: v for k, v in modular(model).items()})
        for name, value in extras.items():
            (staging / name).parent.mkdir(parents=True, exist_ok=True)
            (staging / name).write_text(value, encoding="utf8")
        paths = {
            p.relative_to(staging).as_posix(): digest(p.read_bytes().hex())
            for p in staging.rglob("*")
            if p.is_file()
        }
        old = load(out / ".docviewer-scan")
        mirror = root / "DocViewer.html"
        publish_copy = out == root / OUTPUT and mirror_available(mirror, old)
        (staging / ".docviewer-scan").write_text(
            dump(
                {
                    "schema_version": VERSION,
                    "root": digest(str(root)),
                    "files": paths,
                    "html_build": html_build(),
                    "source_stamp": stamp
                    if stamp is not None
                    else old.get("source_stamp"),
                    "project_html": paths["DocViewer.html"] if publish_copy else None,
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
            with project_copy(mirror, out, old, Path(temp), publish_copy):
                yield
        except BaseException:
            if not staging.exists() and out.exists():
                out.rename(staging)
            if previous.exists():
                previous.rename(out)
            raise


def mirror_available(path, marker):
    """Only replace our last published copy. Do not follow links or adopt other files."""
    if path.is_symlink():
        return False
    if not path.exists():
        return True
    expected = marker.get("project_html")
    return bool(
        expected and path.is_file() and digest(path.read_bytes().hex()) == expected
    )


@contextmanager
def project_copy(path, out, marker, temp, enabled):
    if not enabled:
        yield
        return
    page = temp / "new.html"
    page.write_bytes((out / "DocViewer.html").read_bytes())
    if not mirror_available(path, marker):
        raise ValueError(f"{path} — HTML изменён во время сохранения")
    backup = temp / "old.html"
    if path.exists():
        backup.write_bytes(path.read_bytes())
        page.replace(path)
    else:
        # An unrelated file created concurrently must not be overwritten.
        dest = path.open("xb")
        try:
            with dest:
                dest.write(page.read_bytes())
        except OSError:
            path.unlink(missing_ok=True)
            raise
    try:
        yield
    except BaseException:
        if backup.exists():
            backup.replace(path)
        else:
            path.unlink(missing_ok=True)
        raise
