"""Install a machine-local venv and launch the prebuilt viewer on Windows or macOS."""

import hashlib
import json
import os
import subprocess
import sys
import venv
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def select_model():
    from scanner.review import local_settings

    local = local_settings()
    if (
        os.getenv("DOCVIEWER_AI_MODEL", local.get("DOCVIEWER_AI_MODEL", "auto"))
        != "auto"
    ):
        return
    url = os.getenv(
        "DOCVIEWER_AI_URL", local.get("DOCVIEWER_AI_URL", "http://127.0.0.1:11434/v1")
    ).rstrip("/")
    if url not in {
        "http://127.0.0.1:11434/v1",
        "http://localhost:11434/v1",
        "http://[::1]:11434/v1",
    }:
        return
    try:
        with build_opener(ProxyHandler({})).open(
            url + "/models", timeout=3
        ) as response:
            names = [
                m["id"]
                for m in json.load(response)["data"]
                if "embed" not in m["id"].lower()
            ]
    except (OSError, ValueError, TypeError, KeyError):
        names = []
    if not names:
        print("Запустите Ollama с моделью для анализа кода. Карта работает и без ИИ.")
        return
    if len(names) > 1:
        for i, name in enumerate(names, 1):
            print(i, name)
        value = input("Номер модели для анализа кода (Enter — пропустить) · ").strip()
        if not value.isdigit() or not 1 <= int(value) <= len(names):
            return
        names = [names[int(value) - 1]]
    os.environ["DOCVIEWER_AI_MODEL"] = names[0]
    print("Модель ·", names[0])


def main():
    os.chdir(Path(__file__).resolve().parents[1])
    if sys.version_info < (3, 11):  # noqa: UP036 - bootstrap may run under older Python
        sys.exit("Install Python 3.12 and restart DocViewer.")
    env = Path(".venv")
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        venv.create(env, with_pip=True)
    marker = env / ".portable-ready"
    version = hashlib.sha256(
        Path("requirements.txt").read_bytes()
        + Path("requirements-scanner.txt").read_bytes()
    ).hexdigest()
    if not marker.exists() or marker.read_text() != version:
        subprocess.run(
            [str(python), "-m", "pip", "install", "-r", "requirements-scanner.txt"],
            check=True,
        )
        marker.write_text(version)
    return subprocess.call(
        [str(python), "-m", "scripts.portable", "--start", *sys.argv[1:]]
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--start"]:
        from scripts.launch import choose_folder, serve

        select_model()
        folder = sys.argv[2] if len(sys.argv) > 2 else os.getenv("DOCVIEWER_PROJECTS")
        if not folder:
            folder = choose_folder()
        if folder:
            try:
                serve(folder)
            except RuntimeError as exc:
                sys.exit(str(exc))
    else:
        sys.exit(main())
