"""Static declarations of recurring tasks. Never evaluate project expressions."""

import ast
import re

from .common import SECRET, clean, fact


def task(name, schedule, source, zone=""):
    if not name or not schedule or SECRET.search(name + schedule + zone):
        return
    yield fact(
        "schedule", source, name=clean(name), schedule=clean(schedule), zone=clean(zone)
    )


def python_schedules(node, source):
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        kind = ast.unparse(decorator.func).split(".")[-1]
        if kind not in ("scheduled_job", "repeat_every", "periodic_task"):
            continue
        args = []
        if decorator.args and isinstance(decorator.args[0], ast.Constant):
            args.append(str(decorator.args[0].value))
        zone = ""
        for kw in decorator.keywords:
            if kw.arg == "timezone" and isinstance(kw.value, ast.Constant):
                zone = str(kw.value.value)
            if kw.arg in (
                "seconds",
                "minutes",
                "hours",
                "days",
                "weeks",
                "day_of_week",
                "hour",
                "minute",
                "second",
                "run_every",
            ):
                args.append(kw.arg + "=" + ast.unparse(kw.value))
        if args:
            yield from task(node.name, kind + " · " + ", ".join(args), source, zone)


def schedules(text, ext, src):
    if ext in (".java", ".kt"):
        for match in re.finditer(r"@Scheduled\s*\(([^()]*)\)", text):
            after = text[match.end() : match.end() + 800]
            decl = re.match(
                r"(?:\s*@[\w.]+(?:\([^)]*\))?)*\s*(?:[\w.<>?]+\s+)+(\w+)\s*\(", after
            )
            if not decl:
                continue
            attrs = {}
            for m in re.finditer(r"""(\w+)\s*=\s*(?:"([^"]+)"|([^,]+))""", match[1]):
                attrs[m[1].removesuffix("String")] = (m[2] or m[3]).strip()
            unit = attrs.get("timeUnit", "MILLISECONDS").split(".")[-1].lower()
            parts = []
            for key in ("cron", "fixedRate", "fixedDelay", "initialDelay"):
                if key in attrs:
                    value = attrs[key]
                    if key != "cron" and not value.startswith("P"):
                        value += " " + unit
                    parts.append(key + " · " + value)
            yield from task(
                decl[1], ", ".join(parts), src(match.start()), attrs.get("zone", "")
            )
        return
    for m in re.finditer(
        r"""@(Cron|Interval|Timeout)\(\s*['"]?([^,'"\n)]+)['"]?([^)]*)\)\s*(?:(?:private|public|async|protected|static)\s+)*(\w+)\s*\(""",
        text,
    ):
        zone = re.search(r"""timeZone\s*:\s*['"]([^'"]+)""", m[3])
        yield from task(
            m[4], m[1] + " · " + m[2], src(m.start()), zone[1] if zone else ""
        )
    for m in re.finditer(
        r"""\b(?:cron\.schedule|schedule\.scheduleJob)\(\s*['"]([^'"]+)['"]\s*,\s*(?:async\s+)?(\w+)?""",
        text,
    ):
        yield from task(m[2] or "cron", "cron · " + m[1], src(m.start()))
