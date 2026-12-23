"""Install a machine-local venv and launch the prebuilt viewer on Windows or macOS."""

import hashlib
import os
import subprocess
import sys
import venv
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from uuid import uuid4


@contextmanager
def progress(message, interval=10):
    print(f"[DocViewer] {message}…", flush=True)
    started = monotonic()
    done = Event()

    def report():
        while not done.wait(interval):
            print(
                f"[DocViewer] {message} · прошло {int(monotonic() - started)} с",
                flush=True,
            )

    worker = Thread(target=report, daemon=True)
    worker.start()
    try:
        yield
    finally:
        done.set()
        worker.join()


def windows_environment(root, local):
    location = os.path.normcase(str(root.resolve()))
    key = hashlib.sha256(os.fsencode(location)).hexdigest()[:16]
    return local / "DocViewer" / "venvs" / f"{sys.implementation.cache_tag}-{key}"


def pip_works(python):
    if not python.is_file():
        return False
    try:
        return (
            subprocess.run(
                [str(python), "-I", "-m", "pip", "--version"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
    except OSError:
        return False


def prepare_environment(env):
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    with progress(f"Проверяю окружение и pip · {env}"):
        ready = pip_works(python)
    if not ready:
        if env.exists():
            if env.is_symlink() or not (env / "pyvenv.cfg").is_file():
                raise RuntimeError(f"Проверьте папку окружения DocViewer · {env}")
            backup = env.with_name(f"{env.name}.broken-{uuid4().hex[:8]}")
            env.rename(backup)
            print(
                f"Создаю окружение заново. Предыдущее сохранено в {backup}", flush=True
            )
        with progress("Создаю окружение Python и настраиваю pip"):
            venv.create(env, with_pip=True)
            if not pip_works(python):
                raise RuntimeError(
                    f"Не удалось запустить pip в {env}. Проверьте установку Python."
                )
    marker = env / ".portable-ready"
    with progress("Проверяю список зависимостей"):
        version = hashlib.sha256(
            Path("requirements.txt").read_bytes()
            + Path("requirements-scanner.txt").read_bytes()
        ).hexdigest()
        install = not marker.exists() or marker.read_text() != version
    if install:
        with progress(
            "Устанавливаю зависимости. Первая установка может занять несколько минут"
        ):
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-m",
                    "pip",
                    "install",
                    "-r",
                    "requirements-scanner.txt",
                ],
                check=True,
            )
        marker.write_text(version)
    else:
        print("[DocViewer] Зависимости уже установлены.", flush=True)
    return python


def main():
    with progress(f"Python {sys.version.split()[0]} · открываю папку программы"):
        root = Path(__file__).resolve().parents[1]
        os.chdir(root)
    if sys.version_info < (3, 11):  # noqa: UP036 - bootstrap may run under older Python
        sys.exit("Install Python 3.12 and restart DocViewer.")
    env = root / ".venv"
    if os.name == "nt":
        local = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        env = windows_environment(root, local)
    try:
        python = prepare_environment(env)
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr, file=sys.stderr)
        sys.exit(
            f"Ошибка установки в {env}. Проверьте сообщения выше и доступ к репозиторию пакетов."
        )
    except (OSError, RuntimeError) as exc:
        sys.exit(f"Не удалось подготовить окружение DocViewer · {exc}")
    print("[DocViewer] Загружаю DocViewer…", flush=True)
    return subprocess.call(
        [str(python), "-m", "scripts.portable", "--start", *sys.argv[1:]]
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--start"]:
        with progress("Загружаю компоненты приложения"):
            from scripts.launch import serve

        try:
            serve(sys.argv[2] if len(sys.argv) > 2 else None)
        except (
            RuntimeError,
            ValueError,
            OSError,
            subprocess.CalledProcessError,
        ) as exc:
            sys.exit(str(exc))
    else:
        sys.exit(main())
