import html
import io
import re
import zipfile
from hashlib import sha256
from pathlib import Path

from .analysis_data import report_text
from .catalog import explore
from .definitions import difference_report
from .format import VERSION, manifest, tag_files, versioned
from .snapshot import encode, split

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "web/dist"


def scope(model, root):
    if not root:
        return model
    if not root.startswith("service:"):
        raise KeyError(root)
    keep = set(explore(model, root, "both", 1)["distances"])
    for e in model["edges"]:
        if e["kind"] in ("consume", "publish") and any(
            x in keep and x.startswith(("topic:", "queue:"))
            for x in (e["source"], e["target"])
        ):
            keep.update([e["source"], e["target"]])
    keep.update(n["id"] for n in model["nodes"] if n.get("db") in keep)
    return {
        "schema_version": model.get("schema_version", VERSION),
        "revision": model.get("revision", 0),
        "nodes": [n for n in model["nodes"] if n["id"] in keep],
        "edges": [e for e in model["edges"] if {e["source"], e["target"]} <= keep],
        "warnings": [
            w for w in model["warnings"] if w.removeprefix("Нет описания ") in keep
        ],
    }


def html_build():
    assets = sha256()
    for filename in ("index.html", "app.js", "index.css"):
        assets.update((DIST / filename).read_bytes())
    return assets.hexdigest()


def offline(model):
    model = versioned(model)
    page = (
        (DIST / "index.html")
        .read_text(encoding="utf-8")
        .replace(
            "</head>",
            f'<meta name="docviewer-schema-version" content="{model["schema_version"]}"></head>',
        )
    )
    data = encode(model)
    js = (DIST / "app.js").read_text(encoding="utf-8").replace("</script", r"<\/script")
    css = (DIST / "index.css").read_text(encoding="utf-8")
    page = re.sub(
        r'<link [^>]+href="/index.css"[^>]*>', lambda _: f"<style>{css}</style>", page
    )
    page = re.sub(r'<script [^>]+src="/app.js"[^>]*></script>', "", page)
    return page.replace(
        "</body>",
        f'<script type="application/json" id="snapshot">{data}</script><script>{js}</script></body>',
    )


def modular(model):
    index, files = split(model)
    return {"DocViewer.html": offline(index), **files}


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path, content in files.items():
            z.writestr(path, content)
    return out.getvalue()


def import_archive(files, schema_version=None):
    files = tag_files(files, schema_version)
    version = schema_version or max(
        (
            int(match[1])
            if (match := re.search(r"(?m)^schema_version\s*:\s*(\d+)\s*$", text))
            else 1
        )
        for path, text in files.items()
        if Path(path).suffix.lower() in (".yaml", ".yml")
    )
    return zipped({"manifest.json": manifest(version), **files})


def safe(value):
    return re.sub(r"[^\w .:/-]", "_", value)


def identifier(value, fallback):
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value)
    if not re.match("[A-Za-z]", cleaned) or cleaned.upper() in ("PK", "UK", "FK"):
        return fallback + "_" + cleaned
    return cleaned


def markdown(model):
    nodes = {n["id"]: n for n in model["nodes"]}
    ids = {key: f"N{i}" for i, key in enumerate(nodes)}

    def link(uid):
        return f"[{safe(nodes[uid]['name'])}]({ids[uid]}.md)"

    overview = ["# DocViewer", "", "~~~mermaid", "flowchart LR"]
    for uid, n in nodes.items():
        if n["kind"] != "table":
            overview.append(f'{ids[uid]}["{safe(n["name"])}"]')
    for e in model["edges"]:
        if e["kind"] not in ("access", "er"):
            overview.append(
                f"{ids[e['source']]} -->|{safe(e['label'] or e['kind'])}| {ids[e['target']]}"
            )
    overview.extend(["~~~", ""])
    files = {}
    for uid, n in nodes.items():
        overview.append("- " + link(uid) + " · " + n["kind"])
        lines = [
            "[DocViewer](README.md)",
            "",
            "# " + safe(n["name"]),
            "",
            n.get("description", ""),
            n.get("markdown", ""),
            report_text(n["analysis"]) if n.get("analysis") else "",
            "",
        ]
        for k, v in n.items():
            if (
                k
                not in (
                    "description",
                    "markdown",
                    "analysis",
                    "diagrams",
                    "fields",
                    "definitions",
                    "differences",
                    "endpoints",
                    "schedules",
                    "internals",
                )
                and v
            ):
                lines.append(f"- **{k}** {html.escape(str(v))}")
        if n.get("endpoints") and "### API и контракты" not in n.get("markdown", ""):
            lines.extend(["", "## API и контракты", ""])
            lines.extend("- " + html.escape(endpoint) for endpoint in n["endpoints"])
        if n.get("schedules") and "### Задачи по расписанию" not in n.get(
            "markdown", ""
        ):
            lines.extend(["", "## Задачи по расписанию", ""])
            lines.extend(
                "- "
                + html.escape(
                    " · ".join(
                        filter(
                            None,
                            (job["name"], job["schedule"], job["zone"], job["source"]),
                        )
                    )
                )
                for job in n["schedules"]
            )
        if internals := n.get("internals"):
            lines.extend(["", "## Внутренняя карта", ""])
            names = {
                item["id"]: item.get("name")
                or item.get("endpoint")
                or item.get("symbol", item["id"])
                for key in ("inputs", "operations", "outputs", "modules", "domains")
                for item in internals.get(key, [])
            }
            for key, title in (
                ("domains", "Внутренние домены"),
                ("modules", "Модули"),
                ("inputs", "Входы"),
                ("operations", "Операции"),
                ("outputs", "Выходы"),
            ):
                values = internals.get(key, [])
                if not values:
                    continue
                lines.extend(["", "### " + title, ""])
                for item in values:
                    detail = [
                        item.get("kind", ""),
                        item.get("status", ""),
                        item.get("layer", ""),
                    ]
                    if item.get("domain"):
                        detail.append(
                            "домен " + names.get(item["domain"], item["domain"])
                        )
                    if item.get("paths"):
                        detail.append("пути " + ", ".join(item["paths"]))
                    if item.get("evidence"):
                        detail.append("источники " + ", ".join(item["evidence"]))
                    lines.append(
                        "- **"
                        + html.escape(names.get(item["id"], item["id"]))
                        + "** · "
                        + html.escape(" · ".join(filter(None, detail)))
                    )
                    if item.get("description"):
                        lines.append("  - " + html.escape(item["description"]))
            if internals.get("edges"):
                lines.extend(["", "### Переходы", ""])
                for edge in internals["edges"]:
                    detail = [edge["type"], edge["status"], *edge.get("evidence", [])]
                    if edge.get("candidates"):
                        detail.append("кандидаты " + ", ".join(edge["candidates"]))
                    lines.append(
                        "- "
                        + html.escape(names.get(edge["from"], edge["from"]))
                        + " → "
                        + html.escape(
                            names.get(edge["to"], edge["to"] or "не установлена")
                        )
                        + " · "
                        + html.escape(" · ".join(filter(None, detail)))
                    )
            if internals.get("conflicts"):
                lines.extend(["", "### Конфликты", ""])
                lines.extend(
                    "- " + html.escape(conflict["target"] + " · " + conflict["reason"])
                    for conflict in internals["conflicts"]
                )
        lines.extend(["", "## Связи", ""])
        for e in model["edges"]:
            if uid in (e["source"], e["target"]):
                detail = " ".join(
                    str(v) for k, v in e.items() if k not in ("source", "target") and v
                )
                lines.append(
                    f"- {link(e['source'])} → {link(e['target'])} · {html.escape(detail)}"
                )
        if n["kind"] == "table":
            lines.extend(["", link(n["db"]), ""])
            if n.get("differences"):
                lines.extend(["## Расхождения схем", ""])
                lines.extend(html.escape(line) for line in difference_report(n))
            lines.extend(["## Поля", ""])
            for f in n["fields"]:
                keys = ", ".join(f["keys"])
                required = "обязательное" if f["mandatory"] else "необязательное"
                lines.append(
                    f"- **{f['name']}** · {html.escape(f['type'])} · {required} {keys}"
                )
        if n["kind"] == "db":
            tables = [t for t in nodes.values() if t.get("db") == uid]
            if tables:
                lines.extend(["", "~~~mermaid", "erDiagram"])
                for t in tables:
                    label = safe(t["schema"] + "." + t["name"])
                    lines.append(
                        f'{ids[t["id"]]}["{label}"]' + (" {" if t["fields"] else "")
                    )
                    for f in t["fields"]:
                        dtype = identifier(f["type"], "T")
                        field = identifier(f["name"], "f")
                        lines.append(f"  {dtype} {field} " + ", ".join(f["keys"]))
                    if t["fields"]:
                        lines.append("}")
                for e in model["edges"]:
                    if e["kind"] == "er" and nodes[e["source"]]["db"] == uid:
                        prefix = {"orm": "ORM · ", "logical": "Логическая · "}.get(
                            e.get("relationType"), ""
                        )
                        lines.append(
                            f'{ids[e["source"]]} {e["cardinality"]} {ids[e["target"]]} : "{prefix}{safe(e["label"]) or "relation"}"'
                        )
                lines.extend(["~~~", ""] + ["- " + link(t["id"]) for t in tables])
        files[ids[uid] + ".md"] = "\n".join(lines)
    files["README.md"] = "\n".join(overview)
    return zipped(tag_files(files))
