"""Small, non-executing reader for PlantUML Information Engineering."""

import re

NAME = r"[\w.-]+"
ENTITY = re.compile(
    rf'entity\s+("[^"]+"|{NAME})(?:\s+as\s+({NAME}))?\s*\{{', re.IGNORECASE
)
FIELD = re.compile(rf"(\*)?\s*({NAME})\s*:\s*([^<>]+?)\s*((?:<<[^<>]+>>\s*)*)")
LINK = re.compile(
    rf"({NAME})\s*(\|\||\|o|o\||\}}o|\}}\|)(--|\.\.)"
    rf"(\|\||o\||\|o|o\{{|\|\{{)\s*({NAME})(?:\s*:\s*(.*))?"
)


def parse(text, path, *, sources=None, variants=None):
    tables, aliases, links = {}, {}, []
    current = None
    pending = None
    entity = None
    variant = None
    state = "start"
    for number, line in enumerate(text.splitlines(), 1):

        def fail(reason, number=number):
            raise ValueError(f"{path}:{number} — {reason}")

        # Optional scanner provenance. Older v1 readers skip this comment.
        if (
            sources is not None
            and current is None
            and state == "body"
            and (
                m := re.fullmatch(
                    r"' docviewer-source (migration|orm|diagram) (.+)", line
                )
            )
        ):
            pending = (m[1], m[2])
            continue
        target = current
        if current is not None and variants is not None:
            if m := re.fullmatch(r"' docviewer-variant (orm|diagram) (.+)", line):
                variant = []
                variants.setdefault(entity, []).append((m[1], m[2], variant))
                continue
            if line.startswith("' docviewer-field "):
                line = line.removeprefix("' docviewer-field ").strip()
                if variant is None or not FIELD.fullmatch(line):
                    fail("Некорректное поле варианта схемы")
                target = variant
        line = line.split("'", 1)[0].strip()
        if not line:
            continue
        if state == "start" and line == "@startuml":
            state = "body"
        elif state != "body":
            fail("Ожидалась одна диаграмма @startuml … @enduml")
        elif current is not None:
            if line == "}":
                current = None
            elif line in ("--", "==", ".."):
                continue
            elif m := FIELD.fullmatch(line):
                mandatory, name, dtype, tags = m.groups()
                if any(c["name"] == name for c in target):
                    fail("Повтор поля " + name)
                keys = re.findall(r"<<(PK|FK|UK)>>", tags.upper())
                target.append(
                    {
                        "name": name,
                        "type": dtype.strip(),
                        "mandatory": bool(mandatory),
                        "keys": keys,
                    }
                )
            else:
                fail("Ожидается поле name : type, разделитель или }")
        elif m := ENTITY.fullmatch(line):
            name = m[1].strip('"')
            alias = m[2] or name
            if name in tables or alias in aliases:
                fail("Повтор таблицы или псевдонима")
            entity = name
            variant = None
            aliases[alias] = name
            tables[name] = current = []
            if sources is not None and pending:
                sources[name] = pending
                pending = None
        elif m := LINK.fullmatch(line):
            links.append((number, m.groups()))
        elif line == "@enduml":
            state = "end"
        elif line not in (
            "hide circle",
            "hide methods",
            "skinparam linetype ortho",
            "left to right direction",
        ):
            fail("Неподдерживаемая строка PlantUML")
    if state != "end" or not tables:
        raise ValueError(
            f"{path}:{len(text.splitlines()) + 1} — нет таблиц или диаграмма не закрыта"
        )
    relations = []
    for number, (a, left, line, right, b, label) in links:
        if a not in aliases or b not in aliases:
            raise ValueError(f"{path}:{number} — неизвестная таблица {a} или {b}")
        left = "|o" if left == "o|" else left
        right = "o|" if right == "|o" else right
        relations.append((aliases[a], aliases[b], left + line + right, label or ""))
    return tables, relations
