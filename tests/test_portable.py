import subprocess
from pathlib import Path
from threading import Event

import pytest

from scripts import portable


def test_windows_environment_is_local_and_per_install(tmp_path):
    local = tmp_path / "Local AppData"
    root = tmp_path / "shared" / "DocViewer"
    env = portable.windows_environment(root, local)
    assert env.is_relative_to(local)
    assert env == portable.windows_environment(root, local)
    assert env != portable.windows_environment(root.parent / "other", local)


def test_recover_missing_pip_utils_with_ready_marker(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    Path("requirements.txt").write_text("")
    requirements = Path("requirements-scanner.txt")
    requirements.write_text("")
    env = tmp_path / "Local AppData" / "venv"
    python = portable.prepare_environment(env)
    output = capsys.readouterr().out
    assert output.index("Создаю окружение") < output.index("Устанавливаю зависимости")
    assert portable.prepare_environment(env) == python
    assert "Зависимости уже установлены" in capsys.readouterr().out
    utils = next(env.glob("**/site-packages/pip/_internal/utils"))
    utils.rename(utils.with_name("missing"))
    assert not portable.pip_works(python)
    assert portable.prepare_environment(env) == python
    assert portable.pip_works(python)
    (backup,) = env.parent.glob("venv.broken-*")
    assert (backup / ".portable-ready").is_file()
    marker = env / ".portable-ready"
    previous = marker.read_bytes()
    requirements.write_text("docviewer-unavailable-package==0.0.0")
    with pytest.raises(subprocess.CalledProcessError):
        portable.prepare_environment(env)
    assert marker.read_bytes() == previous


def test_leave_unrelated_folder_intact(tmp_path):
    with pytest.raises(RuntimeError):
        portable.prepare_environment(tmp_path)
    assert tmp_path.is_dir()


def test_progress_reports_while_waiting(monkeypatch):
    messages = []
    tick = Event()

    def record(message, *, flush):
        assert flush
        messages.append(message)
        if "прошло" in message:
            tick.set()

    monkeypatch.setattr(portable, "print", record, raising=False)
    with portable.progress("Проверка", interval=0.01):
        assert messages[0] == "[DocViewer] Проверка…"
        assert tick.wait(2)
    assert "Проверка · прошло" in messages[1]
