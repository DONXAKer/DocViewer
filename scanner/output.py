"""Shared web/CLI output writer."""

import os
import tempfile
from contextlib import contextmanager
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

from .common import digest, dump, yml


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
        from .common import load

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
            raise ValueError(
                "Файлы изменены вручную. Сохраните копию и переименуйте папку результата или задайте --output"
            )


@contextmanager
def publish(out, files, evidence, review, warnings, root, revision=1):
    """Keep the previous output available for rollback through the caller's commit."""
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
    page = offline(model)
    out.parent.mkdir(parents=True, exist_ok=True)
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
        for name, value in [
            ("DocViewer.html", page),
            ("architecture.json", dump(model)),
            ("evidence.json", dump({"schema_version": VERSION, "evidence": evidence})),
            (
                "unresolved.yaml",
                yml({"schema_version": VERSION, "unresolved": review.pending}),
            ),
            ("scan-report.md", report),
        ]:
            (staging / name).write_text(value, encoding="utf8")
        paths = {
            p.relative_to(staging).as_posix(): digest(p.read_bytes().hex())
            for p in staging.rglob("*")
            if p.is_file()
        }
        (staging / ".docviewer-scan").write_text(
            dump(
                {"schema_version": VERSION, "root": digest(str(root)), "files": paths}
            ),
            encoding="utf-8",
        )
        with publication_lock(out):
            _check_output(out, root)
            previous = Path(temp) / "previous"
            if out.exists():
                out.rename(previous)
            try:
                staging.rename(out)
                yield model, files
            except BaseException:
                if not staging.exists() and out.exists():
                    out.rename(staging)
                if previous.exists():
                    previous.rename(out)
                raise
    print(summary)
    print(f"Замечаний {len(set(warnings))} · {out}/scan-report.md")
