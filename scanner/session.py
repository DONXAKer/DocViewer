"""One scan transaction shared by the web UI and CLI."""

import logging
import os
import traceback
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from threading import get_ident
from time import monotonic

from app.export import DIST

from .common import clean, digest, slug
from .discovery import source_stamp
from .output import check_output, publish
from .pipeline import analyze


@contextmanager
def scan_log(home, root, client):
    logger = logging.getLogger(f"docviewer.scan.{get_ident()}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        folder = home / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            folder / "scans.log", maxBytes=2 * 1024**2, backupCount=3, encoding="utf-8"
        )
    except OSError:
        # Diagnostic output must never prevent a scan or its rollback.
        handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(process)d %(client)s %(project)s %(message)s"
        )
    )
    logger.addHandler(handler)
    try:
        yield logging.LoggerAdapter(
            logger, {"client": client, "project": clean(root.name)}
        )
    finally:
        logger.removeHandler(handler)
        handler.close()


@contextmanager
def scan_project(root, out, home, args, *, client, revision=1, progress=None):
    args.progress = progress
    state = home / "projects" / (slug(root.name) + "-" + digest(str(root))[:12])
    warnings = []
    with scan_log(home, root, client) as log:
        phase = "проверка"
        log.info("Начало сканирования · редакция %s", revision)
        try:
            check_output(out, root)
            if not (DIST / "app.js").exists():
                raise ValueError(
                    "Сначала соберите интерфейс: cd web && npm ci && npm run build"
                )
            phase = "анализ"
            stamp = source_stamp(root, {out, home}, progress)
            started = monotonic()
            data = analyze(root, out, home, state, args, warnings)
            log.info("Анализ · %.2f с", monotonic() - started)
            started = monotonic()
            phase = "публикация"
            if getattr(args, "progress", None):
                args.progress("Сохранение карты", out.name)
            with publish(
                out,
                *data,
                warnings,
                root,
                revision=revision,
                progress=progress,
                stamp=stamp,
            ) as (
                model,
                files,
            ):
                for node in model["nodes"]:
                    if node.get("differences"):
                        log.warning(
                            "Расхождения · %s · полей %d · %s",
                            clean(node["id"]),
                            len(node["differences"]),
                            ", ".join(clean(d["service"]) for d in node["definitions"]),
                        )
                log.info("Публикация · %.2f с", monotonic() - started)
                phase = "сохранение"
                yield model, files
            log.info(
                "Готово · объектов %d · связей %d · предупреждений %d",
                len(model["nodes"]),
                len(model["edges"]),
                len(model["warnings"]),
            )
        except BaseException as exc:
            # Do not log request bodies, SQL parameters, source text or credentials.
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            detail = (
                clean(exc)
                if type(exc) is ValueError
                else clean(getattr(exc, "detail", getattr(exc, "strerror", "")))
            )
            log.error(
                "Ошибка · %s · %s · %s:%d · %s",
                phase,
                type(exc).__name__,
                os.path.basename(frame.filename),
                frame.lineno,
                detail,
            )
            raise
