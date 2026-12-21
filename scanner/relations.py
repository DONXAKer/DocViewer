"""Extract model associations without asserting database constraints."""

import ast
import re
from collections import defaultdict


def python_link(call, prop, annotation, django):
    fn = ast.unparse(call.func).split(".")[-1]
    if fn not in ("relationship", "ForeignKey", "OneToOneField", "ManyToManyField"):
        return
    if fn != "relationship" and not django:
        return
    opts = {kw.arg: ast.unparse(kw.value) for kw in call.keywords}
    target = (
        ast.unparse(call.args[0])
        if call.args
        else opts.get("to", opts.get("argument", ""))
    )
    if not target:
        names = re.findall(r"\w+", annotation)
        target = next(
            (x for x in reversed(names) if x not in ("None", "Optional", "Mapped")), ""
        )
    target = target.strip("'\"").split(".")[-1]
    if not re.fullmatch(r"\w+", target):
        return
    many = (
        fn == "ManyToManyField"
        or bool(re.search(r"(?i)\b(list|set|sequence)\[", annotation))
        or opts.get("uselist") == "True"
    )
    column = opts.get("db_column", "").strip("'\"")
    if django and not many:
        column = column or prop + "_id"
    if not column:
        match = re.search(
            r"\b(\w+_id)\b",
            opts.get("foreign_keys", "") + " " + opts.get("primaryjoin", ""),
        )
        if match:
            column = match[1]
    return {
        "target": target,
        "prop": prop,
        "column": column,
        "inverse": many and fn == "relationship",
        "one": fn == "OneToOneField",
        "many": fn == "ManyToManyField" or "secondary" in opts,
    }


def annotated_links(block, ext):
    links = []
    for m in re.finditer(r"@(ManyToOne|OneToOne|OneToMany|ManyToMany)\b", block):
        part = re.split(
            r";|@(?>ManyToOne|OneToOne|OneToMany|ManyToMany)\b", block[m.end() :], 1
        )[0][:800]
        join = re.search(
            r"""@JoinColumn\s*\(\s*\{?\s*(?:name\s*[:=]\s*)?["'](\w+)""", part
        )
        # Strip annotation arguments (including nested ForeignKey(NO_CONSTRAINT)).
        decl = re.sub(r"\((?:[^()]|\([^()]*\))*\)", " ", part)
        decl = re.sub(
            r"@\w+|\b(?:private|protected|public|final|lateinit|var|val|override)\b",
            " ",
            decl,
        ).strip()
        if ext == ".java":
            match = re.match(r"(?:\w+<)?(\w+)>?\s+(\w+)", decl)
            if not match:
                continue
            target, prop = match.groups()
        else:
            match = re.search(r"(\w+)[?!]?\s*:\s*(?:\w+<)?(\w+)", decl)
            if not match:
                continue
            prop, target = match.groups()
            arrow = re.search(r"=>\s*(\w+)", part)
            if arrow:
                target = arrow[1]
        links.append(
            {
                "target": target,
                "prop": prop,
                "column": join[1] if join else "",
                "inverse": m[1] == "OneToMany",
                "one": m[1] == "OneToOne",
                "many": m[1] == "ManyToMany",
            }
        )
    return links


def resolve_links(schema, items):
    """Match classes only after discovering all table mappings, including other files."""
    aliases = defaultdict(set)
    for t in schema.tables:
        aliases[t.rsplit(".", 1)[1].lower()].add(t)
    for item in items:
        if item.get("model"):
            aliases[item["model"].lower()].add(schema.full(item["name"]))
    candidates = []
    for item in items:
        child = schema.full(item["name"])
        if child not in schema.tables:
            continue
        # A ForeignKey in SQLAlchemy metadata is evidence of a model link.
        # Only a constraint in the replayed migrations proves a physical FK.
        for col, target in item.get("refs", {}).items():
            parent = schema.full(target)
            if col not in schema.tables[child] or parent not in schema.tables:
                schema.warnings.append(
                    f"{item['source']} — неизвестная ссылка ORM {child}.{col} → {parent}"
                )
                continue
            if child.rsplit(".", 1)[0] != parent.rsplit(".", 1)[0]:
                schema.warnings.append(f"ORM между схемами · {parent} / {child}")
                continue
            candidates.append((False, parent, child, col, col, {}, item["source"]))
        for link in item.get("links", []):
            target = link["target"]
            options = {child} if target == "self" else aliases[target.lower()]
            if len(options) != 1:
                schema.warnings.append(
                    f"{item['source']} — неоднозначная или неизвестная ORM-модель {target}"
                )
                continue
            parent = next(iter(options))
            if parent not in schema.tables:
                continue
            a, b = (child, parent) if link.get("inverse") else (parent, child)
            if a.rsplit(".", 1)[0] != b.rsplit(".", 1)[0]:
                schema.warnings.append(f"ORM между схемами · {a} / {b}")
                continue
            col = link.get("column", "")
            prop = link["prop"]
            if not col and not link.get("inverse"):
                col = next(
                    (x for x in (prop + "_id", prop + "Id") if x in schema.tables[b]),
                    "",
                )
            candidates.append((not bool(col), a, b, col, prop, link, item["source"]))
    seen = set()
    for _, a, b, col, prop, link, source in sorted(candidates, key=lambda x: x[:5]):
        if col and (b, col) in schema.refs:
            if schema.refs[b, col] != a:
                schema.warnings.append(f"{source} — ORM расходится с FK {b}.{col}")
            continue
        if not col and (
            any({x, y} == {a, b} for (x, _), y in schema.refs.items())
            or frozenset((a, b)) in seen
        ):
            continue
        key = (b, col or prop, a)
        if key in schema.logical:
            continue
        seen.add(frozenset((a, b)))
        required = schema.tables[b].get(col, {}).get("mandatory", False)
        card = (
            "}o..o{"
            if link.get("many")
            else ("||" if required else "|o")
            + ".."
            + ("o|" if link.get("one") else "o{")
        )
        schema.logical[key] = source
        schema.relations.append((a, b, card, "[ORM] " + (col or prop)))
