"""Desktop entry points used by the Windows launchers."""

import argparse
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from threading import Thread

import httpx
import uvicorn

from app.build_info import LOADED

HOST = "127.0.0.1"


def ready(url):
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            page = client.get(url)
            if page.status_code != 200 or "<title>DocViewer" not in page.text:
                return False
            catalog = client.get(url + "api/catalog")
            if (
                catalog.status_code != 200
                or not {"revision", "nodes"} <= catalog.json().keys()
            ):
                return False
            status = client.get(url + "api/status")
            info = status.json() if status.status_code == 200 else {}
            if (
                info.get("running") != LOADED
                or info.get("installed") != LOADED
                or not LOADED["frontend"]
            ):
                raise RuntimeError(
                    f"На {url} запущена другая сборка DocViewer. Остановите прежний сервер в его терминале (Ctrl+C), затем повторите запуск."
                )
            return True
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def open_when_ready(url):
    for _ in range(60):
        try:
            available = ready(url)
        except RuntimeError as exc:
            print(exc)
            return
        if available:
            print(f"DocViewer запущен на {url}. Для остановки нажмите Ctrl+C.")
            webbrowser.open(url)
            return
        time.sleep(0.25)
    print(f"Не удалось подтвердить готовность {url}. Проверьте сообщения сервера.")


def serve(folder):
    port = int(os.environ.get("DOCVIEWER_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise ValueError("DOCVIEWER_PORT должен быть от 1 до 65535")
    url = f"http://{HOST}:{port}/"
    if ready(url):
        print(
            f"Открывается уже запущенный DocViewer на {url}. Для смены папки перезапустите сервер."
        )
        webbrowser.open(url)
        return
    with socket.socket() as probe:
        try:
            probe.bind((HOST, port))
        except OSError as exc:
            raise OSError(f"Порт {port} недоступен. Проверьте DOCVIEWER_PORT.") from exc

    default = Path.home() / "Code"
    root = (
        folder
        or os.getenv("DOCVIEWER_PROJECTS")
        or (default if default.is_dir() else Path.cwd())
    )
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Папка проектов не найдена · {root}")
    os.environ["DOCVIEWER_PROJECTS"] = str(root)
    print(f"Папка проектов · {root}")
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True)
    Thread(target=open_when_ready, args=(url,), daemon=True).start()
    uvicorn.run("app.main:app", host=HOST, port=port)


def choose_folder():
    try:
        from tkinter import TclError, Tk, filedialog
    except ImportError:
        return input("Укажите папку проекта · ").strip().strip('"')
    try:
        window = Tk()
    except TclError:
        return input("Укажите папку проекта · ").strip().strip('"')
    window.withdraw()
    try:
        return filedialog.askdirectory(
            parent=window, title="Выберите проект для DocViewer", mustexist=True
        )
    finally:
        window.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["serve", "scan"])
    parser.add_argument("folder", nargs="?")
    args = parser.parse_args()
    if not all(
        (Path("web/dist") / name).is_file()
        for name in ("app.js", "index.html", "index.css", "build.txt")
    ):
        sys.exit("Соберите интерфейс по разделу Windows в README.md")
    if args.action == "serve":
        serve(args.folder)
    else:
        folder = args.folder or choose_folder()
        if folder:
            sys.exit(
                subprocess.call(
                    [sys.executable, "-m", "scanner", folder, "--incremental", "--open"]
                )
            )


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit(130)
