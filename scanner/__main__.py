"""Generate an import bundle without a running server or database."""

import argparse
import os
import sys
import webbrowser
from pathlib import Path

import yaml
from pydantic import ValidationError

from app.format import OUTPUT

from .session import scan_project


def run(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("project", type=Path)
    cli.add_argument("--output", type=Path)
    cli.add_argument("--profile", default="default")
    cli.add_argument(
        "--schema", dest="db_schema", help="Схема для таблиц без явно указанной схемы"
    )
    cli.add_argument("--base-url")
    cli.add_argument("--model")
    cli.add_argument(
        "--workers",
        type=int,
        choices=range(1, 17),
        help="Число процессов анализа сервисов",
    )
    for flag in (
        "no-ai",
        "non-interactive",
        "review",
        "open",
        "recursive",
    ):
        cli.add_argument(
            "--" + flag,
            action="store_true",
            help="Рекурсивный обход включён по умолчанию"
            if flag == "recursive"
            else None,
        )
    cli.add_argument(
        "--incremental", action=argparse.BooleanOptionalAction, default=True
    )
    args = cli.parse_args(argv)
    if args.db_schema is not None:
        import re

        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,80}", args.db_schema):
            cli.error("Некорректное имя схемы")
    root = args.project.expanduser().resolve()
    if not root.is_dir():
        raise ValueError("Укажите каталог проекта")
    out = (args.output or root / OUTPUT).expanduser()
    if out.is_symlink():
        raise ValueError("Каталог результата не должен быть ссылкой")
    out = out.resolve()
    home = (
        Path(os.environ.get("DOCVIEWER_HOME", "~/.docviewer-scanner"))
        .expanduser()
        .resolve()
    )
    if root.is_relative_to(out) or home.is_relative_to(out):
        raise ValueError("Укажите отдельную папку результата")
    with scan_project(root, out, home, args, client="cli") as (model, _files):
        print(out / "viewer-import.zip")
        print(out / "DocViewer.html")
    if args.open:
        url = (out / "DocViewer.html").as_uri()
        if sys.platform == "darwin":
            import subprocess

            subprocess.run(["open", url], check=False)
        else:
            webbrowser.open(url)
    return model


if __name__ == "__main__":
    try:
        run()
    except (KeyboardInterrupt, EOFError):
        sys.exit("Остановлено. Принятые решения сохранены.")
    except (ValidationError, yaml.YAMLError):
        sys.exit("Ошибка формата данных сканера. Проверьте конфигурацию.")
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
