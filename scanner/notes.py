"""Only explicit, per-field overrides survive regeneration."""

import re
import zipfile
from pathlib import PurePosixPath

import yaml

from app.catalog import LIMIT, read_service
from app.format import require_version

from .common import load, yml

EDITABLE = {"description", "domain", "owner", "repository", "internals", "schema_version"}


def manual_changes(out, before, after):
    """Use the verified import archive as the original YAML, including old v1 scans."""
    if not isinstance(before, dict) or not before:
        raise ValueError("Повреждён список файлов результата")
    changed = sorted(
        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
    )
    for name in changed:
        if (
            name not in before
            or name not in after
            or not re.fullmatch(r"services/[\w.-]+/service\.yaml", name)
        ):
            raise ValueError(
                f"{out / name} — файлы изменены вручную. Сохраните копию или задайте --output"
            )
    # Compare only edited members, even when the project exceeds the upload limit.
    original = {}
    try:
        with zipfile.ZipFile(out / "viewer-import.zip") as archive:
            for name in changed:
                path = PurePosixPath(name).relative_to("services")
                member = archive.getinfo(str(path))
                if member.file_size > LIMIT:
                    raise ValueError(f"{name} — файл превышает лимит сверки 8 МиБ")
                original[path] = archive.read(member).decode("utf-8-sig")
    except (zipfile.BadZipFile, KeyError, RuntimeError) as exc:
        raise ValueError("Не удалось прочитать исходное описание в ZIP") from exc
    edits = {}
    for name in changed:
        path = PurePosixPath(name).relative_to("services")
        current = (out / name).read_text(encoding="utf-8")
        read_service(current, name)
        old, new = yaml.safe_load(original[path]), yaml.safe_load(current)
        keys = {
            k
            for k in old.keys() | new.keys()
            if k not in old or k not in new or old[k] != new[k]
        }
        if not keys or not keys <= EDITABLE:
            raise ValueError(
                f"{out / name} — изменены вручную поля вне списка description, domain, owner, repository и internals или оформление"
            )
        edits[path.parts[0]] = {k: new.get(k, "") for k in keys}
    return edits


def read_notes(out):
    path = out / "service-notes.json"
    if not path.exists():
        return {}
    data = load(path)
    if (
        not data
        or not isinstance(data, dict)
        or not isinstance(data.get("services"), dict)
    ):
        raise ValueError("Повреждены правки сервисов")
    require_version(data.get("schema_version"), path)
    for fields in data["services"].values():
        if not isinstance(fields, dict):
            raise ValueError("Недопустимые поля сервиса")
        for key, value in fields.items():
            if key not in EDITABLE:
                raise ValueError("Недопустимые поля сервиса")
            if key == "internals" and not isinstance(value, dict):
                raise ValueError("Недопустимая внутренняя карта")
            if key == "schema_version" and value not in (1, 2):
                raise ValueError("Недопустимая версия сервиса")
            if key in {"description", "domain", "owner", "repository"} and not isinstance(value, str):
                raise ValueError("Недопустимые поля сервиса")
    return data["services"]


def apply_notes(files, notes):
    result = files.copy()
    for sid, fields in notes.items():
        path = sid + "/service.yaml"
        if path in result:
            result[path] = yml({**yaml.safe_load(result[path]), **fields})
    return result
