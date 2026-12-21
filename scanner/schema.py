"""Conservative schema replay. No project code or SQL is executed."""

import ast
import re
import xml.etree.ElementTree as ET

import yaml

from app.plant import parse

from .common import clean
from .relations import resolve_links

try:
    import sqlglot
except ImportError:
    sqlglot = None


def split(text, delimiter=","):
    parts = []
    start = depth = 0
    quote = None
    for i, c in enumerate(text):
        if quote:
            if c == quote:
                quote = None
        elif c in "'`\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and c == delimiter:
            parts.append(text[start:i].strip())
            start = i + 1
    return parts + [text[start:].strip()]


def field(dtype, required=False, keys=()):
    dtype = re.sub(r"[^\w ()\[\],.-]", "_", dtype)[:80] or "UNKNOWN"
    return {"type": dtype, "mandatory": required or "PK" in keys, "keys": list(keys)}


def migrate_python(text, path):
    tree = ast.parse(text)

    def val(arg):
        if isinstance(arg, (ast.Attribute, ast.Name)):
            return ast.unparse(arg).split(".")[-1]
        if isinstance(arg, ast.Constant):
            return str(arg.value)
        if isinstance(arg, ast.Call):
            return ast.unparse(arg.func).split(".")[-1]
        return ""

    def args(n):
        return {k.arg: val(k.value) for k in n.keywords}

    def column(n, name=""):
        if not isinstance(n, ast.Call):
            return ""
        kw = args(n)
        dtype = val(n) if name else val(n.args[1]) if len(n.args) > 1 else "UNKNOWN"
        name = name or (val(n.args[0]) if n.args else kw.get("name", ""))
        sql = name + " " + dtype
        if kw.get("primary_key") == "True":
            sql += " PRIMARY KEY"
        if kw.get("unique") == "True":
            sql += " UNIQUE"
        if kw.get("nullable") == "False" or (
            dtype.endswith("Field") and kw.get("null") != "True"
        ):
            sql += " NOT NULL"
        for a in n.args:
            if isinstance(a, ast.Call) and val(a) == "ForeignKey" and a.args:
                sql += " REFERENCES " + val(a.args[0]).rsplit(".", 1)[0]
        if (
            dtype in ("ForeignKey", "OneToOneField")
            and "to" in kw
            and kw.get("db_constraint") != "False"
        ):
            sql += "_ref REFERENCES " + kw["to"].replace(".", "_")
        return sql

    for fn in tree.body:
        if not (
            isinstance(fn, ast.FunctionDef)
            and fn.name == "upgrade"
            or isinstance(fn, ast.ClassDef)
            and fn.name == "Migration"
        ):
            continue
        for n in ast.walk(fn):
            if not isinstance(n, ast.Call):
                continue
            call = ast.unparse(n.func)
            args0 = [val(a) for a in n.args]
            kw = args(n)
            if (
                call == "op.create_table"
                and args0
                and isinstance(n.args[0], ast.Constant)
            ):
                cols = [column(a) for a in n.args[1:] if val(a) == "Column"]
                yield "CREATE TABLE " + args0[0] + " (" + ", ".join(cols) + ")"
            elif (
                call in ("op.add_column", "op.drop_column", "op.rename_table")
                and len(args0) >= 2
            ):
                yield (
                    "ALTER TABLE "
                    + args0[0]
                    + " "
                    + {
                        "op.add_column": "ADD " + column(n.args[1]),
                        "op.drop_column": "DROP COLUMN " + args0[1],
                        "op.rename_table": "RENAME TO " + args0[1],
                    }[call]
                )
            elif call == "op.drop_table" and args0:
                yield "DROP TABLE " + args0[0]
            elif call == "migrations.CreateModel":
                cols = []
                table = path.parent.parent.name + "_" + kw.get("name", "").lower()
                for k in n.keywords:
                    if k.arg == "fields":
                        for pair in getattr(k.value, "elts", []):
                            if isinstance(pair, ast.Tuple) and len(pair.elts) == 2:
                                cols.append(column(pair.elts[1], val(pair.elts[0])))
                    if k.arg == "options" and isinstance(k.value, ast.Dict):
                        for a, b in zip(k.value.keys, k.value.values):
                            if val(a) == "db_table":
                                table = val(b)
                yield "CREATE TABLE " + table + " (" + ", ".join(cols) + ")"
            elif call.startswith(("op.", "migrations.")):
                yield "UNSUPPORTED"


def liquibase(text, xml):
    if xml:
        if "<!DOCTYPE" in text:
            raise ValueError()

        def convert(e):
            obj = dict(e.attrib)
            for child in e:
                tag = child.tag.split("}")[-1]
                if tag == "column":
                    obj.setdefault("columns", []).append({"column": convert(child)})
                else:
                    obj[tag] = convert(child)
            return obj

        changes = [
            (e.tag.split("}")[-1], convert(e))
            for cs in ET.fromstring(text).iter()
            if cs.tag.split("}")[-1] == "changeSet"
            for e in cs
        ]
    else:
        changes = [
            (k, v)
            for cs in yaml.safe_load(text)["databaseChangeLog"]
            for change in cs.get("changeSet", {}).get("changes", [])
            for k, v in change.items()
        ]
    for k, obj in changes:
        table = obj.get("tableName", "")
        cols = []
        for c in obj.get("columns", []):
            col = c["column"]
            spec = col["name"] + " " + col.get("type", "UNKNOWN")
            constraints = col.get("constraints", {})
            for key, token in [
                ("primaryKey", "PRIMARY KEY"),
                ("unique", "UNIQUE"),
                ("nullable", "NOT NULL"),
            ]:
                if str(constraints.get(key)).lower() == (
                    "false" if key == "nullable" else "true"
                ):
                    spec += " " + token
            if "references" in constraints:
                spec += " REFERENCES " + constraints["references"]
            cols.append(spec)
        if k == "createTable":
            yield "CREATE TABLE " + table + " (" + ", ".join(cols) + ")"
        elif k == "addColumn":
            for col in cols:
                yield "ALTER TABLE " + table + " ADD " + col
        elif k == "dropTable":
            yield "DROP TABLE " + table
        elif k == "dropColumn":
            yield "ALTER TABLE " + table + " DROP COLUMN " + obj["columnName"]
        elif k == "renameColumn":
            yield (
                "ALTER TABLE "
                + table
                + " RENAME COLUMN "
                + obj["oldColumnName"]
                + " TO "
                + obj["newColumnName"]
            )
        elif k == "addForeignKeyConstraint":
            yield (
                "ALTER TABLE "
                + obj["baseTableName"]
                + " ADD FOREIGN KEY ("
                + obj["baseColumnNames"]
                + ") REFERENCES "
                + obj["referencedTableName"]
            )
        else:
            yield "UNSUPPORTED"


class Schema:
    def __init__(self, warnings, default="public"):
        self.tables = {}
        self.refs = {}
        self.relations = []
        self.logical = {}
        self.deleted = set()
        self.notes = []
        self.sources = {}
        self.origins = {}
        self.variants = {}
        self.warnings = warnings
        self.default = default
        self.reset_path()

    def reset_path(self):
        self.search_path = (self.default,)
        self.session_path = self.search_path

    def full(self, name, *, create=False):
        if "." in name:
            return name
        if not self.search_path:
            raise ValueError("Неизвестная схема")
        if not create:
            for ns in self.search_path:
                if ns + "." + name in self.tables:
                    return ns + "." + name
        return self.search_path[0] + "." + name

    def set_path(self, sql, source):
        match = re.fullmatch(
            r"(?i)SET (?:(LOCAL|SESSION) )?search_path\s*(?:TO\s+|=\s*)(.+)", sql
        )
        if sql.upper().startswith("RESET ") or (
            match and match[2].upper() == "DEFAULT"
        ):
            path = (self.default,)
        else:
            path = (
                tuple(s.strip().strip("'") for s in match[2].split(","))
                if match
                else ()
            )
            if not path or not all(
                re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,80}", ns) for ns in path
            ):
                path = ()
                self.warnings.append(
                    f"{source} — неопределённый search_path, операции без схемы пропущены"
                )
        self.search_path = path
        if not match or (match[1] or "").upper() != "LOCAL":
            self.session_path = path

    def add_column(self, table, col):
        col = re.sub(r"^CONSTRAINT\s+\S+\s+", "", col.strip(), flags=re.IGNORECASE)
        fields = self.tables[table]
        ref = re.search(r"(?i)REFERENCES\s+([\w.]+)", col)
        constraint = re.match(
            r"(?i)(PRIMARY KEY|FOREIGN KEY|UNIQUE)\s*\(([^)]+)\)", col
        )
        if constraint:
            key = {"PRIMARY KEY": "PK", "FOREIGN KEY": "FK", "UNIQUE": "UK"}[
                constraint[1].upper()
            ]
            for name in constraint[2].split(","):
                name = name.strip()
                if name not in fields:
                    raise ValueError()
                if key not in fields[name]["keys"]:
                    fields[name]["keys"].append(key)
                if key == "PK":
                    fields[name]["mandatory"] = True
                if ref:
                    self.refs[table, name] = self.full(ref[1])
            return
        if re.match(r"(?i)(KEY|INDEX|CHECK|UNIQUE KEY)\b", col):
            self.notes.append(table + " " + clean(col.split("(")[0]))
            return
        match = re.fullmatch(r"(\w+)\s+(.+)", col)
        if not match:
            raise ValueError()
        name, declaration = match.groups()
        # A type may include spaces and precision before its final qualifier.
        boundary = re.search(
            r"(?i)\s+(?:NOT NULL|NULL|PRIMARY KEY|FOREIGN KEY|UNIQUE|REFERENCES|"
            r"CONSTRAINT|CHECK|DEFAULT|COLLATE|GENERATED|IDENTITY|AUTO_INCREMENT|"
            r"AUTOINCREMENT|COMMENT|CHARACTER SET|ON UPDATE|ENCODE|USING)\b",
            declaration,
        )
        dtype = declaration[: boundary.start()] if boundary else declaration
        if field(dtype)["type"] != dtype:
            self.warnings.append(
                f"{table}.{name} — проверьте тип колонки · {clean(dtype)}"
            )
        keys = [
            key
            for pattern, key in [
                ("PRIMARY KEY", "PK"),
                ("UNIQUE", "UK"),
                ("REFERENCES", "FK"),
            ]
            if re.search(r"(?i)\b" + pattern + r"\b", col)
        ]
        fields[name] = field(dtype, "NOT NULL" in col.upper(), keys)
        if ref:
            self.refs[table, name] = self.full(ref[1])

    def apply(self, sql, source):
        sql = re.sub(r"\s+", " ", sql.replace('"', "").replace("`", "")).strip()
        if not sql:
            return
        if (
            re.match(r"(?i)(?:SET (?:(?:LOCAL|SESSION) )?|RESET )search_path\b", sql)
            or sql.upper() == "RESET ALL"
        ):
            self.set_path(sql, source)
            return
        if re.fullmatch(r"(?i)(?:COMMIT|END|ROLLBACK)(?: WORK| TRANSACTION)?", sql):
            self.search_path = self.session_path
            return
        if m := re.match(
            r"(?i)CREATE TABLE (?:IF NOT EXISTS )?([\w.]+)\s*\((.*)\)", sql
        ):
            name = self.full(m[1], create=True)
            if name in self.tables:
                self.warnings.append(f"{source} — повтор CREATE {name}")
                return
            self.tables[name] = {}
            self.sources[name] = source
            self.origins[name] = "migration"
            self.deleted.discard(name)
            cols = split(m[2])
            for col in sorted(
                cols,
                key=lambda c: bool(
                    re.match(r"(?i)(?:constraint|primary|foreign|unique)\b", c)
                ),
            ):
                if col:
                    self.add_column(name, col)
        elif m := re.match(r"(?i)DROP TABLE (?:IF EXISTS )?([\w.]+)", sql):
            table = self.full(m[1])
            self.tables.pop(table, None)
            self.deleted.add(table)
            self.refs = {
                k: v for k, v in self.refs.items() if k[0] != table and v != table
            }
        elif m := re.match(r"(?i)ALTER TABLE (?:ONLY )?([\w.]+) (.*)", sql):
            table = self.full(m[1])
            fields = self.tables[table]
            for part in split(m[2]):
                if a := re.match(r"(?i)ADD (?:COLUMN )?(?:IF NOT EXISTS )?(.*)", part):
                    self.add_column(table, a[1])
                elif a := re.match(r"(?i)DROP COLUMN (?:IF EXISTS )?(\w+)", part):
                    fields.pop(a[1], None)
                    self.refs.pop((table, a[1]), None)
                elif a := re.match(r"(?i)RENAME COLUMN (\w+) TO (\w+)", part):
                    fields[a[2]] = fields.pop(a[1])
                    if (table, a[1]) in self.refs:
                        self.refs[table, a[2]] = self.refs.pop((table, a[1]))
                elif a := re.match(r"(?i)RENAME TO ([\w.]+)", part):
                    dest = table.rsplit(".", 1)[0] + "." + a[1]
                    self.tables[dest] = self.tables.pop(table)
                    self.deleted.add(table)
                    self.sources[dest] = source
                    self.origins[dest] = "migration"
                    self.refs = {
                        (dest if t == table else t, c): dest if v == table else v
                        for (t, c), v in self.refs.items()
                    }
                    table = dest
                elif a := re.match(
                    r"(?i)ALTER (?:COLUMN )?(\w+) (TYPE|SET NOT NULL|DROP NOT NULL)\s*(.*)",
                    part,
                ):
                    if a[2].upper() == "TYPE":
                        fields[a[1]]["type"] = field(a[3])["type"]
                    else:
                        fields[a[1]]["mandatory"] = a[2].upper() == "SET NOT NULL"
                else:
                    raise ValueError()
        elif re.match(r"(?i)CREATE (?:UNIQUE )?INDEX|COMMENT ON", sql):
            self.notes.append(clean(sql.split(" IS ")[0]))
        elif not re.match(
            r"(?i)(BEGIN|END|COMMIT|INSERT|SELECT|UPDATE|DELETE|SET|CREATE SCHEMA|CREATE EXTENSION)\b",
            sql,
        ):
            raise ValueError()

    def diagram(self, ns):
        subset = {t: f for t, f in self.tables.items() if t.rsplit(".", 1)[0] == ns}
        aliases = {t: f"t{i}" for i, t in enumerate(sorted(subset))}
        lines = ["@startuml"]
        for t, alias in aliases.items():
            source = " ".join(self.sources[t].splitlines())
            lines.append(f"' docviewer-source {self.origins[t]} {source}")
            lines.append('entity "' + t.rsplit(".", 1)[1] + '" as ' + alias + " {")
            # Extra definitions travel as ordinary comments in a v1 diagram.
            # Only the main definition produces an entity and ER links.
            for origin, path, columns in [
                (None, "", subset[t]),
                *self.variants.get(t, []),
            ]:
                prefix = "  "
                if origin:
                    lines.append(
                        f"' docviewer-variant {origin} " + " ".join(path.splitlines())
                    )
                    prefix = "' docviewer-field "
                for name, f in columns.items():
                    lines.append(
                        prefix
                        + ("* " if f["mandatory"] else "")
                        + name
                        + " : "
                        + f["type"]
                        + "".join(" <<" + k + ">>" for k in f["keys"])
                    )
            lines.append("}")
        for (t, c), dest in sorted(self.refs.items()):
            if t in subset and dest in subset and c in subset[t]:
                f = subset[t][c]
                card = (
                    ("||" if f["mandatory"] else "|o")
                    + "--"
                    + ("o|" if "UK" in f["keys"] else "o{")
                )
                lines.append(f"{aliases[dest]} {card} {aliases[t]} : {c}")
        for a, b, card, label in self.relations:
            if a in aliases and b in aliases:
                lines.append(f"{aliases[a]} {card} {aliases[b]} : {label}")
        return "\n".join(lines + ["@enduml", ""])


def migration(path, text):
    return (
        path.suffix == ".sql"
        or (
            path.suffix == ".py"
            and ("migrations" in path.parts or "versions" in path.parts)
        )
        or (path.suffix in (".xml", ".yaml", ".yml") and "databaseChangeLog" in text)
    )


def schema(files, orm, warnings, default):
    result = Schema(warnings, default)

    def order(p):
        return (
            p.stem.lower() in ("schema", "init"),
            [int(x) if x.isdigit() else x for x in re.split("(\\d+)", str(p))],
        )

    paths = sorted([p for p, t in files.items() if migration(p, t)], key=order)
    # Prefer Alembic revision ancestry over generated file names.
    revs = {}
    for p in paths:
        if p.suffix == ".py" and (
            m := re.search(r"""(?m)^revision[^=]*=\s*['"]([\w-]+)""", files[p])
        ):
            revs[m[1]] = p
    ordered = []
    while paths:
        for path in paths:
            m = re.search(r"""(?m)^down_revision[^=]*=\s*['"]([\w-]+)""", files[path])
            if not m or revs.get(m[1]) not in paths:
                break
        else:
            warnings.append("Цикл миграций")
        ordered.append(path)
        paths.remove(path)
    for p in ordered:
        # Migration files may run in separate sessions. A SET in one file
        # must not silently change the configured schema for ORM or other files.
        result.reset_path()
        text = files[p]
        try:
            if p.suffix == ".sql":
                text = re.sub(
                    r"(?ims)^\s*--\s*(?:\+goose\s+Down|migrate:down|\+migrate Down).*",
                    "",
                    text,
                )
                text = re.sub(r"(?s)/\*.*?\*/|--[^\n]*", " ", text)
                statements = split(text, ";")
            elif p.suffix == ".py":
                statements = migrate_python(text, p)
            else:
                statements = liquibase(text, p.suffix == ".xml")
            for stmt in statements:
                try:
                    if sqlglot and re.match(r"(?i)^CREATE TABLE", stmt):
                        try:
                            stmt = sqlglot.parse_one(stmt).sql()
                        except sqlglot.errors.SqlglotError:
                            pass
                    result.apply(stmt, str(p))
                except (KeyError, ValueError):
                    warnings.append(f"{p} — неподдерживаемая операция DDL")
        except (
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            AttributeError,
            ET.ParseError,
            yaml.YAMLError,
            SyntaxError,
            RecursionError,
        ):
            warnings.append(f"{p} — неполная миграция")
    result.reset_path()
    for item in orm:
        name = result.full(item["name"])
        if item.get("implicit"):
            names = [t for t in result.tables if t.lower() == name.lower()]
            if len(names) == 1:
                name = names[0]
                item["name"] = name
        if name in result.deleted:
            continue
        if name not in result.tables:
            result.tables[name] = item["fields"]
            result.sources[name] = item["source"]
            result.origins[name] = "orm"
        elif item["fields"] and item["fields"] != result.tables[name]:
            result.variants.setdefault(name, []).append(
                ("orm", item["source"], item["fields"])
            )
    for p, t in files.items():
        if p.suffix != ".puml":
            continue
        try:
            tables, rels = parse(t, str(p))
        except ValueError:
            warnings.append(f"{p} — неподдерживаемая ER-диаграмма")
            continue
        for name, fields in tables.items():
            full = result.full(name)
            if full in result.deleted:
                continue
            columns = {
                f["name"]: field(f["type"], f["mandatory"], f["keys"]) for f in fields
            }
            if full in result.tables:
                if columns != result.tables[full]:
                    result.variants.setdefault(full, []).append(
                        ("diagram", str(p), columns)
                    )
            else:
                result.tables[full] = columns
                result.sources[full] = str(p)
                result.origins[full] = "diagram"
        for parent, child, card, label in rels:
            if (result.full(child), label) not in result.refs:
                result.relations.append(
                    (result.full(parent), result.full(child), card, clean(label))
                )
    resolve_links(result, orm)
    return result
