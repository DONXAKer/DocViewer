"""Reconcile descriptions of a single physical table from several services."""

from collections import defaultdict

ORIGINS = {"migration": "Миграция", "diagram": "PlantUML", "orm": "ORM"}


def reconcile(table, definitions, warnings):
    # Prefer migrations. Break ties by coverage, then stable service/file names.
    definitions.sort(
        key=lambda d: (
            list(ORIGINS).index(d["origin"]),
            -len(d["fields"]),
            d["service"],
            d["source"],
        )
    )
    if len(definitions) == 1:
        table["fields"] = definitions[0]["fields"]
        return
    by_name = defaultdict(list)
    for index, definition in enumerate(definitions):
        for field in definition["fields"]:
            by_name[field["name"]].append((index, field))

    table["fields"] = []
    differences = []
    for name, entries in by_name.items():
        table["fields"].append(entries[0][1])
        signatures = {
            (field["type"], field["mandatory"], frozenset(field["keys"]))
            for _, field in entries
        }
        if len(signatures) == 1 and len(entries) == len(definitions):
            continue
        differences.append(
            {
                "name": name,
                "conflicting": len(signatures) > 1,
                "values": [{"definition": index, **field} for index, field in entries],
            }
        )
    if not differences:
        return
    table["differences"] = differences
    table["definitions"] = [
        {
            "service": d["service"],
            "source": d["source"],
            "origin": d["origin"],
            "count": len(d["fields"]),
        }
        for d in definitions
    ]
    conflicts = sum(d["conflicting"] for d in differences)
    services = ", ".join(dict.fromkeys(d["service"] for d in definitions))
    warnings.append(
        f"Расхождения схем · {table['db'][3:]}/{table['schema']}.{table['name']} · "
        f"разные свойства полей — {conflicts}, неполные описания — {len(differences) - conflicts} · {services}"
    )


def difference_report(table):
    """Human-readable detail for scanner and Markdown exports."""
    if not table.get("differences"):
        return []
    lines = [f"### {table['db'][3:]}/{table['schema']}.{table['name']}", ""]
    for i, d in enumerate(table["definitions"], 1):
        lines.append(
            f"{i}. {d['service']} · {ORIGINS[d['origin']]} · {d['source']} · полей {d['count']}"
        )
    lines.extend(
        [
            "",
            "По умолчанию используется первый вариант. Сохранённое решение имеет приоритет. Отсутствие поля в описании не означает, что оно удалено из БД.",
            "",
        ]
    )
    for diff in table["differences"]:
        variants = []
        for field in diff["values"]:
            required = (
                "обязательное" if field["mandatory"] else "без отметки обязательности"
            )
            variants.append(
                f"№{field['definition'] + 1} {field['type']} {required} {' '.join(field['keys'])}".strip()
            )
        lines.append(f"- {diff['name']} · " + " / ".join(variants))
        if decision := diff.get("decision"):
            if diff.get("stale"):
                lines.append("  - Источники изменились. Проверьте прежнее решение.")
            if column := decision.get("column"):
                label = "Прежний вариант" if diff.get("stale") else "На карте"
                lines.append(
                    f"  - {label} · {column['type']} {' '.join(column['keys'])} · "
                    + (
                        "обязательное"
                        if column["mandatory"]
                        else "без отметки обязательности"
                    )
                )
            if decision["note"]:
                lines.append(
                    "  - Комментарий · " + " ".join(decision["note"].splitlines())
                )
    return lines + [""]
