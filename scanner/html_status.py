"""Read-only checks for the saved project and its standalone HTML."""

from app.export import html_build
from app.format import OUTPUT

from .common import load
from .discovery import source_stamp
from .output import destinations, mirror_available


def check_page(root, home, model):
    out = root / OUTPUT
    page = root / "DocViewer.html"
    managed = out / page.name
    marker_file = out / ".docviewer-scan"
    snapshot = out / "architecture.json"
    if any(p.is_symlink() for p in (out, marker_file, snapshot, managed)):
        return "blocked", "В папке результата обнаружена символическая ссылка."
    marker = load(marker_file)
    if not mirror_available(page, marker):
        return (
            "blocked",
            "В корне уже есть другой или изменённый DocViewer.html. Перенесите его перед обновлением.",
        )
    try:
        with destinations(root, out, model.get("folders", {}), inspect_only=True) as (
            _,
            children,
            edits,
        ):
            changed = bool(edits) or any(local for _, local in children.values())
            nested_missing = any(
                not (folder / OUTPUT / page.name).is_file() for folder in children
            )
    except ValueError as exc:
        return "blocked", str(exc)[:500]
    if changed:
        return (
            "stale",
            "Описания сервисов изменились. Перечитайте проект для применения правок.",
        )
    if not page.exists() or not managed.exists() or nested_missing:
        return (
            "missing",
            "Готовой копии HTML нет. Перечитайте проект для создания файла.",
        )
    disk = load(snapshot)
    if disk != model:
        return "stale", "Сохранённая карта изменилась. Перечитайте проект."
    if not marker.get("source_stamp"):
        return "stale", "Для проверки исходников нужно один раз перечитать проект."
    if marker["source_stamp"] != source_stamp(root, {out, home}):
        return (
            "stale",
            "Исходники или конфигурация изменились. Требуется обновить HTML.",
        )
    if (
        marker.get("html_build") != html_build()
        or marker["project_html"] != marker["files"][managed.name]
    ):
        return (
            "stale",
            "Версия карты или интерфейса изменилась. Требуется обновить HTML.",
        )
    return "ready", "Автономная карта соответствует сохранённому проекту."
