"""Language adapters. Only identifiers and normalized operations leave this module."""

import ast
import importlib
import re
from functools import lru_cache

from .common import SECRET, address, fact
from .enterprise import (
    DESCRIPTORS,
    VIEWS,
    class_scopes,
    declaration_mask,
    declaration_span,
    descriptor_facts,
    java_facts,
    view_facts,
)
from .relations import annotated_links, python_link
from .schedules import python_schedules, schedules
from .schema import field, sqlglot

LANGS = {
    ".java": "java",
    ".kt": "kotlin",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
}
QUOTED = r"""["'`]([^"'`]+)["'`]"""
URLVAR = r"""(?:process\.env\.|os\.(?:getenv|environ\.get)\(\s*["']|os\.environ\[["'])([\w.-]+)"""


@lru_cache
def parser(ext):
    try:
        from tree_sitter import Language, Parser

        mod = importlib.import_module("tree_sitter_" + LANGS[ext])
        method = {".tsx": "language_tsx", ".ts": "language_typescript"}.get(
            ext, "language"
        )
        return Parser(Language(getattr(mod, method)()))
    except (ImportError, AttributeError, TypeError, ValueError):
        return None


def mask(text, ext):
    if ext in LANGS and (p := parser(ext)):
        raw = bytearray(text.encode())
        nodes = [p.parse(bytes(raw)).root_node]
        while nodes:
            n = nodes.pop()
            if "comment" in n.type:
                raw[n.start_byte : n.end_byte] = re.sub(
                    rb"[^\n]", b" ", raw[n.start_byte : n.end_byte]
                )
            else:
                nodes.extend(n.children)
        return raw.decode()
    pattern = (
        r"""(?s)("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`[^`]*`)|/\*.*?\*/|//[^\n]*"""
    )
    return re.sub(pattern, lambda m: m[1] or "\n" * m[0].count("\n"), text)


def expression(arg):
    arg = arg.strip()
    if arg.startswith(('f"', "f'")):
        arg = re.sub(r"\{" + URLVAR + r"""["']\s*[)\]]\}""", r"${\1}", arg[1:])
        arg = re.sub(r"(?<!\$)\{([\w.]+)\}", r"${\1}", arg)
    if m := re.match(QUOTED, arg):
        return re.sub(r"\$\{process\.env\.([\w.-]+)\}", r"${\1}", m[1])
    if m := re.match(URLVAR, arg):
        return "${" + m[1] + "}"
    if m := re.match(r"([\w.]+)\s*\+\s*" + QUOTED, arg):
        return "${" + m[1] + "}" + m[2]
    if m := re.match(r"([\w.]+)", arg):
        return "${" + m[1] + "}"
    return "${unknown}"


def sql_access(query, source):
    if not re.match(r"(?is)^\s*(select|insert|delete|update|with)\b", query):
        return []
    # An UPDATE sentence in a log has no assignment clause.
    if re.match(r"(?i)^\s*update\b", query) and not re.search(r"(?i)\bset\b", query):
        return []
    if sqlglot:
        try:
            from sqlglot import exp

            tree = sqlglot.parse_one(query)
            tables = list(tree.find_all(exp.Table))
            modified = (
                tree.this
                if isinstance(tree, (exp.Update, exp.Delete, exp.Insert))
                else None
            )
            if isinstance(modified, exp.Schema):
                modified = modified.this
            return [
                fact(
                    "access",
                    source,
                    name=(t.db + "." if t.db else "") + t.name,
                    op="write" if t is modified else "read",
                )
                for t in tables
                if t.name
            ]
        except (sqlglot.errors.SqlglotError, AttributeError):
            pass
    return [
        fact(
            "access",
            source,
            name=m[2],
            op="read" if m[1].lower() in ("from", "join") else "write",
        )
        for m in re.finditer(
            r'(?i)\b(delete\s+from|insert\s+into|update|from|join)\s+["`]?([\w.]+)',
            query,
        )
        if not m[2].endswith(".")
    ]


def python_facts(text, path):
    tree = ast.parse(text)
    result = []
    prefixes = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        variable = ast.unparse(node.targets[0])
        fn = ast.unparse(call.func).split(".")[-1]
        if fn == "APIRouter":
            prefixes[variable] = next(
                (
                    k.value.value
                    for k in call.keywords
                    if k.arg == "prefix" and isinstance(k.value, ast.Constant)
                ),
                "",
            )
        if fn == "Table" and call.args and isinstance(call.args[0], ast.Constant):
            columns, refs = {}, {}
            for c in call.args[2:]:
                if (
                    not isinstance(c, ast.Call)
                    or len(c.args) < 2
                    or not isinstance(c.args[0], ast.Constant)
                ):
                    continue
                options = {k.arg: ast.unparse(k.value) for k in c.keywords}
                tags = [
                    key
                    for key, prop in [("PK", "primary_key"), ("UK", "unique")]
                    if options.get(prop) == "True"
                ]
                key = str(c.args[0].value)
                if m := re.search(r"ForeignKey\(" + QUOTED, ast.unparse(c)):
                    refs[key] = m[1].rsplit(".", 1)[0]
                columns[key] = field(
                    ast.unparse(c.args[1]).split("(")[0].split(".")[-1],
                    options.get("nullable") == "False",
                    tags,
                )
            result.append(
                fact(
                    "orm",
                    f"{path}:{node.lineno}",
                    name=str(call.args[0].value),
                    model=variable,
                    fields=columns,
                    refs=refs,
                )
            )
    for n in ast.walk(tree):
        source = f"{path}:{getattr(n, 'lineno', 1)}"
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            result.extend(python_schedules(n, source))
        if isinstance(n, ast.ClassDef):
            django = any(
                ast.unparse(b) in ("Model", "models.Model", "django.db.models.Model")
                for b in n.bases
            )
            name = path.parent.name + "_" + n.name.lower() if django else ""
            fields, refs, links = {}, {}, []
            for x in n.body:
                if isinstance(x, ast.ClassDef) and x.name == "Meta":
                    m = re.search(r"db_table\s*=\s*" + QUOTED, ast.unparse(x))
                    if m:
                        name = m[1]
                if not isinstance(x, (ast.Assign, ast.AnnAssign)):
                    continue
                key = ast.unparse(
                    x.targets[0] if isinstance(x, ast.Assign) else x.target
                )
                if key == "__tablename__" and isinstance(x.value, ast.Constant):
                    name = str(x.value.value)
                if not isinstance(x.value, ast.Call):
                    continue
                call = x.value
                fn = ast.unparse(call.func).split(".")[-1]
                annotation = (
                    ast.unparse(x.annotation) if isinstance(x, ast.AnnAssign) else ""
                )
                if association := python_link(call, key, annotation, django):
                    links.append(association)
                    if fn in ("relationship", "ManyToManyField"):
                        continue
                    key = association["column"]
                if fn not in (
                    "mapped_column",
                    "Column",
                    "ForeignKey",
                ) and not fn.endswith("Field"):
                    continue
                kw = {a.arg: ast.unparse(a.value) for a in call.keywords}
                args = call.args[:]
                if (
                    args
                    and isinstance(args[0], ast.Constant)
                    and fn in ("Column", "mapped_column")
                ):
                    key = str(args.pop(0).value)
                dtype = (
                    ast.unparse(args[0]).split("(")[0]
                    if args and fn in ("Column", "mapped_column")
                    else fn
                )
                keys = [
                    k
                    for k, opt in [("PK", "primary_key"), ("UK", "unique")]
                    if kw.get(opt) == "True"
                ]
                if not django and (
                    m := re.search(r"ForeignKey\(" + QUOTED, ast.unparse(call))
                ):
                    refs[key] = m[1].rsplit(".", 1)[0]
                fields[key] = field(
                    dtype,
                    kw.get("nullable") == "False"
                    or (django and kw.get("null") != "True"),
                    keys,
                )
            if name:
                result.append(
                    fact(
                        "orm",
                        source,
                        name=name,
                        fields=fields,
                        refs=refs,
                        model=n.name,
                        links=links,
                    )
                )
        if not isinstance(n, ast.Call):
            continue
        fn = ast.unparse(n.func)
        arg = (
            ast.unparse(n.args[0])
            if n.args
            else next(
                (
                    ast.unparse(k.value)
                    for k in n.keywords
                    if k.arg
                    in ("url", "queue", "routing_key", "topic", "path", "name", "rule")
                ),
                "",
            )
        )
        val = expression(arg) if arg not in ('""', "''") else ""
        if (
            fn in ("select", "session.query", "insert", "update", "delete")
            and n.args
            and isinstance(n.args[0], ast.Name)
        ):
            result.append(
                fact(
                    "model_access",
                    source,
                    name=n.args[0].id,
                    op="read" if fn in ("select", "session.query") else "write",
                )
            )
        elif fn == "open" or fn.endswith(
            (".read_text", ".read_bytes", ".write_text", ".write_bytes")
        ):
            operation = (
                "write"
                if fn.endswith((".write_text", ".write_bytes"))
                else next(
                    (
                        "write"
                        for arg in [*n.args[1:], *(k.value for k in n.keywords if k.arg == "mode")]
                        if isinstance(arg, ast.Constant)
                        and isinstance(arg.value, str)
                        and re.search(r"[wa+]", arg.value)
                    ),
                    "read",
                )
            )
            target = val or "${" + fn.rsplit(".", 1)[0] + "}"
            result.append(fact("file", source, path=target, op=operation))
        elif fn.endswith(".schedule") and "observer" in fn.lower():
            result.append(fact("file", source, path=val, op="watch"))
        elif fn.endswith(".websocket"):
            result.append(fact("websocket", source, value=val, op="consume"))
        elif fn.endswith((".command", "ArgumentParser")):
            result.append(fact("cli", source, value=val or "main"))
        elif m := re.fullmatch(
            r"(?:requests|httpx|client|session|aiohttp|http_client)\.(get|put|post|patch|delete)",
            fn,
        ):
            result.append(fact("call", source, target=val, method=m[1].upper()))
        elif re.fullmatch(
            r"(?:app|router|api|bp|blueprint)\.(get|put|post|delete|patch|route)|path|re_path",
            fn,
        ):
            receiver, _, verb = fn.rpartition(".")
            methods = [verb.upper()]
            if verb == "route":
                declared = next(
                    (kw.value for kw in n.keywords if kw.arg == "methods"), None
                )
                if (
                    declared is None
                    or isinstance(declared, ast.Constant)
                    and declared.value is None
                ):
                    methods = ["GET"]
                elif isinstance(declared, (ast.List, ast.Tuple, ast.Set)):
                    methods = [
                        v.value.upper()
                        for v in declared.elts
                        if isinstance(v, ast.Constant)
                        and isinstance(v.value, str)
                        and v.value.isalpha()
                    ]
                else:
                    # Dynamic method lists cannot be inferred safely.
                    continue
            route = str(prefixes.get(receiver, "")) + val
            for method in dict.fromkeys(methods):
                result.append(fact("endpoint", source, value=method + " " + route))
        elif (
            fn.endswith(("execute", "executemany", "text", "raw"))
            and n.args
            and isinstance(n.args[0], ast.Constant)
        ):
            result.extend(sql_access(str(n.args[0].value), source))
        elif fn.endswith(
            (
                "KafkaConsumer",
                "AIOKafkaConsumer",
                "producer.send",
                "producer.send_and_wait",
                "consumer.subscribe",
            )
        ):
            result.append(
                fact(
                    "topic",
                    source,
                    target=val,
                    op="publish" if "producer" in fn else "consume",
                )
            )
        elif fn.endswith(
            (".basic_publish", ".basic_consume", ".apply_async", ".task", ".send_task")
        ):
            for k in n.keywords:
                if k.arg in ("routing_key", "queue"):
                    result.append(
                        fact(
                            "queue",
                            source,
                            target=expression(ast.unparse(k.value)),
                            op="consume"
                            if fn.endswith(("consume", "task"))
                            else "publish",
                        )
                    )
        elif m := re.search(r"(\w+)\.objects\.(\w+)", fn):
            result.append(
                fact(
                    "model_access",
                    source,
                    name=m[1],
                    op="write"
                    if m[2] in ("create", "delete", "update", "save", "bulk_create")
                    else "read",
                )
            )
        elif m := re.search(
            r"(?:redis|cache|redis_client|redisClient)\.(get|set|delete|setex|hget|hset)$",
            fn,
            re.IGNORECASE,
        ):
            ttl = next(
                (
                    k.value.value
                    for k in n.keywords
                    if k.arg in ("ex", "timeout")
                    and isinstance(k.value, ast.Constant)
                    and isinstance(k.value.value, int)
                ),
                None,
            )
            if (
                m[1] == "setex"
                and len(n.args) > 1
                and isinstance(n.args[1], ast.Constant)
                and isinstance(n.args[1].value, int)
            ):
                ttl = n.args[1].value
            key = (
                val
                if re.fullmatch(r"[\w:.$-]{1,60}(?:\{\w+\})?", val)
                and not SECRET.search(val)
                else ""
            )
            result.append(
                fact(
                    "cache",
                    source,
                    op="read" if "get" in m[1] else "write",
                    key=key,
                    ttl=ttl if ttl and ttl > 0 else None,
                )
            )
        elif (
            fn.endswith(("create_engine", "MongoClient", "from_url", "connect"))
            and "://" in val
        ):
            result.append(fact("connection", source, value=val))
    return result


def rtk_calls(text, src):
    """RTK Query API slices with direct queries or a shared request builder."""
    bases = {
        expression(m[1])
        for m in re.finditer(
            r"""\bfetchBaseQuery\s*\(\s*\{[^{}]*?\bbaseUrl\s*:\s*("[^"]+"|'[^']+'|\x60[^\x60]+\x60|[\w.]+)""",
            text,
        )
    }
    if re.search(r"\bfetchBaseQuery\s*\(\s*\{\s*baseUrl\s*[,}]", text):
        bases.add("${baseUrl}")
    if "axiosBaseQuery" in text:
        for m in re.finditer(r"url:\s*`\$\{(\w+)\}\$\{baseUrl\}\$\{url\}`", text):
            bases.add("${" + m[1] + "}")
    if len(bases) != 1:
        return
    base = bases.pop()

    def call(pos, path, method):
        return fact(
            "call",
            src(pos),
            target=base,
            endpoint=path,
            method=method.upper(),
            client="RTK Query",
        )

    def route(raw):
        # Remove optional query expressions and keep just the path parameter names.
        raw = re.split(r"\$\{\w+\s*\?|\?", raw)[0]
        return re.sub(r"\$\{(?:encodeURIComponent\()?(\w+)[^}]*\}", r"{\1}", raw)

    literal_pattern = r"""(?:`((?:\$\{[^}]*\}|\$(?!\{)|[^`$])*)`|["']([^"']+)["'])"""
    for query in re.finditer(r"\bquery\s*:\s*(?:\([^()]*\)|\w+)\s*=>\s*\(?\s*", text):
        body = text[query.end() : query.end() + 2000]
        body = re.sub(r"^\{\s*return\s+", "", body)
        if literal := re.match(literal_pattern, body):
            yield call(query.start(), route(literal[1] or literal[2] or ""), "GET")
        elif body.startswith("{"):
            head = re.split(
                r"\}\s*\)?\s*[,;]\s*(?:\w+\s*:\s*(?:build|builder)\.|\})|\n\s*\}\s*\)?\s*[,;]|\b(?:body|params|headers)\s*:",
                body,
                maxsplit=1,
            )[0]
            url = re.search(r"\burl\s*:\s*" + literal_pattern, head)
            method = re.search(r"\bmethod\s*:\s*" + QUOTED, head)
            if url:
                yield call(
                    query.start(),
                    route(url[1] or url[2] or ""),
                    method[1] if method else "GET",
                )
        elif re.match(r"path\s*;", body):
            yield call(query.start(), "{path}", "GET")

    # A wrapper may take the URL as the first argument and set the method once
    # for every mutation. Count only referenced entries of a literal route map.
    methods = set(
        re.findall(
            r"""\burl\s*,\s*method\s*:\s*['"](GET|POST|PUT|PATCH|DELETE)['"]""",
            text,
            re.IGNORECASE,
        )
    )
    if len(methods) != 1 or not re.search(r"\bquery\s*:\s*\w+\(\s*url\b", text):
        return
    method = methods.pop()
    paths = {}
    for obj in re.finditer(r"\bconst\s+(\w+)\s*=\s*\{([^{}]+)\}", text):
        for prop in re.finditer(r"""(\w+)\s*:\s*['"](/[\w./-]+)['"]""", obj[2]):
            paths[obj[1] + "." + prop[1]] = prop[2]
    for usage in re.finditer(r"\(\s*(\w+\.\w+)\s*[,)]", text):
        if usage[1] in paths:
            yield call(usage.start(), paths[usage[1]], method)


def java_url(text, match):
    arg = re.split(r"[,;]", text[match.start(2) : match.start(2) + 800], maxsplit=1)[
        0
    ].strip()
    if re.fullmatch(r"\w+", arg):
        definitions = list(
            re.finditer(
                r"\b(?:String|URI|var)\s+" + re.escape(arg) + r"\s*=\s*([^;]{1,800});",
                text[: match.start()],
            )
        )
        if not definitions or "}" in text[definitions[-1].end() : match.start()]:
            return expression(arg)
        arg = definitions[-1][1]
    arg = re.sub(r"^new\s+URI\s*\(", "", arg)
    if "+" not in arg and ".get" not in arg:
        return expression(arg)
    parts = []
    for part in re.split(r"\s*\+\s*", arg):
        if literal := re.match(QUOTED, part):
            parts.append(literal[1])
        elif getter := re.fullmatch(r"(\w+)(?:\.get(\w+)\(\))?\.get(\w+)\(\)\)?", part):
            section = getter[2] or getter[1]
            parts.append("${" + section + "." + getter[3] + "}")
        elif name := re.match(r"(\w+)", part):
            parts.append("{" + name[1] + "}" if parts else "${" + name[1] + "}")
        else:
            return expression(arg)
    return "".join(parts).split("?")[0]


def route_facts(text, ext, src):
    feign = re.search(r"@FeignClient\s*\(([^)]*)\)", text)
    if ext in {".java", ".kt"}:
        # Spring path constraints concatenated from a constant do not alter the route shape.
        text = re.sub(r'\{(\w+):"\s*\+\s*[\w.]+\s*\+\s*"\}', r"{\1}", text)
    base = re.search(
        r"@(?:RequestMapping|Controller)\(\s*(?:(?:value|path)\s*=\s*)?" + QUOTED, text
    )

    masked = ""
    class_deprecated = False
    if ext in {".java", ".kt"} and "@Deprecated" in text:
        masked = declaration_mask(text)
        cls = re.search(r"\b(?:class|interface|record)\s+\w+", masked)
        class_deprecated = cls and re.search(r"@Deprecated\b", masked[: cls.start()])

    def mark(value, pos):
        if class_deprecated or (
            masked
            and re.search(r"@Deprecated\b", masked[declaration_span(masked, pos)])
        ):
            return value + " (deprecated)"
        return value

    if base and not feign:
        for declaration in re.finditer(
            r"@(Get|Post|Put|Delete|Patch)Mapping\b(?:\s*\(\s*\)|(?!\s*\())", text
        ):
            yield fact(
                "endpoint",
                src(declaration.start()),
                value=mark(
                    declaration[1].upper() + " /" + base[1].strip("/"),
                    declaration.start(),
                ),
            )
    routes = list(
        re.finditer(
            r"(?i)(?:@|\bapp\.|\brouter\.)(get|post|put|delete|patch)(?:Mapping)?\s*\(\s*(?:(?:value|path)\s*=\s*)?"
            + QUOTED,
            text,
        )
    )
    if feign:
        m = re.search(r"url\s*=\s*" + QUOTED, feign[1]) or re.search(QUOTED, feign[1])
        if m:
            for r in routes or [None]:
                yield fact(
                    "call",
                    src(feign.start()),
                    target=m[1],
                    method=r[1].upper() if r else "HTTP",
                    endpoint=r[2] if r else "",
                )
    else:
        for m in routes:
            yield fact(
                "endpoint",
                src(m.start()),
                value=mark(
                    m[1].upper()
                    + " "
                    + (
                        "/"
                        + (base[1] if base else "").strip("/")
                        + "/"
                        + m[2].lstrip("/")
                    ).replace("//", "/"),
                    m.start(),
                ),
            )


def other_facts(text, path):
    ext = path.suffix
    text = mask(text, ext)
    src = lambda pos: f"{path}:{text.count(chr(10), 0, pos) + 1}"
    if ext in {".java", ".kt"} and re.search(
        r"\bimport\s+com\.pengrad\.telegrambot\.", text
    ):
        for listener in re.finditer(r"\.setUpdatesListener\s*\(", text):
            yield fact(
                "telegram",
                src(listener.start()),
                direction="in",
                value="Получение обновлений Telegram",
            )
        for sender in re.finditer(r"\bSendMessage\s*\(", text):
            if re.search(r"\.execute\s*\(", text):
                yield fact(
                    "telegram",
                    src(sender.start()),
                    direction="out",
                    value="Отправка сообщений Telegram",
                )
    for m in re.finditer(
        r"\b(?:fs\.)?(readFileSync|writeFileSync|readFile|writeFile)\s*\(\s*" + QUOTED,
        text,
    ):
        yield fact(
            "file",
            src(m.start()),
            path=m[2],
            op="write" if m[1].lower().startswith("write") else "read",
        )
    for m in re.finditer(
        r"\bFiles\.(readString|writeString|readAllBytes|write|readAllLines|lines)\s*\(\s*(?:Path\.of|Paths\.get)\s*\(\s*" + QUOTED,
        text,
    ):
        yield fact(
            "file",
            src(m.start()),
            path=m[2],
            op="write" if m[1].lower().startswith("write") else "read",
        )
    if re.search(r"\bWatchService\b", text):
        for m in re.finditer(r"\.register\s*\(", text):
            yield fact("file", src(m.start()), path="watch", op="watch")
    if ext in LANGS:
        for m in re.finditer(
            r"@(?:OnMessage|WebSocket|ServerEndpoint)\b(?:\s*\(\s*" + QUOTED + r")?|\.websocket\s*\(\s*" + QUOTED,
            text,
        ):
            yield fact(
                "websocket",
                src(m.start()),
                value=m[1] or m[2] or "message",
                op="consume",
            )
        for m in re.finditer(r"(?:socket|session)\.(?:send|sendText)\s*\(", text):
            yield fact("websocket", src(m.start()), value="message", op="publish")
        if re.search(r"\bpublic\s+static\s+void\s+main\s*\(|\bprocess\.argv\b", text):
            yield fact("cli", src(0), value="main")
    if ext == ".proto":
        for m in re.finditer(r"\brpc\s+(\w+)", text):
            yield fact("endpoint", src(m.start()), value="gRPC " + m[1])
        return
    if ext == ".prisma":
        for m in re.finditer(r"(?s)model\s+(\w+)\s*\{(.*?)\}", text):
            fields = {}
            for c in re.finditer(
                r"(?m)^\s*(\w+)\s+(Int|String|Boolean|DateTime|Decimal|Float|BigInt|Bytes|Json)(\??)(.*)$",
                m[2],
            ):
                fields[c[1]] = field(
                    c[2],
                    not c[3],
                    [k for k, opt in [("PK", "@id"), ("UK", "@unique")] if opt in c[4]],
                )
            links = []
            for rel in re.finditer(
                r"(?m)^\s*(\w+)\s+(\w+)\??\s+@relation\([^)]*?fields:\s*\[\s*(\w+)",
                m[2],
            ):
                links.append({"prop": rel[1], "target": rel[2], "column": rel[3]})
            mapped = re.search(r"@@map\(" + QUOTED, m[2])
            yield fact(
                "orm",
                src(m.start()),
                name=mapped[1] if mapped else m[1],
                fields=fields,
                model=m[1],
                links=links,
            )
        return
    for m in re.finditer(
        r"\b(\w+)Repository\.(find\w*|get\w*|save\w*|delete\w*|count|exists\w*)\(", text
    ):
        yield fact(
            "model_access",
            src(m.start()),
            name=m[1],
            op="write" if m[2].startswith(("save", "delete")) else "read",
        )
    for m in re.finditer(r"\b(?:db|database)\.collection\(" + QUOTED, text):
        yield fact("collection", src(m.start()), name=m[1])
    if ext in LANGS and ("fetchBaseQuery" in text or "axiosBaseQuery" in text):
        yield from rtk_calls(text, src)
    if ext in LANGS:
        yield from schedules(text, ext, src)
    if ext in (".java", ".kt") and "ServletRegistrationBean" in text:
        registrations = list(
            re.finditer(
                r"""\bServletRegistrationBean(?:<[^>]*>)?\s*\(\s*\w+\s*,\s*["'](/[^"']+)["']""",
                text,
            )
        )
        if len(registrations) == 1:
            for method in sorted(
                set(re.findall(r"\bdo(Get|Post|Put|Delete|Patch)\s*\(", text))
            ):
                yield fact(
                    "endpoint",
                    src(registrations[0].start()),
                    value=method.upper() + " " + registrations[0][1],
                )
    if ext in {".java", ".kt"} and "@" in text:
        package = re.search(r"\bpackage\s+([\w.]+)\s*;", text)
        ejb_import = bool(re.search(r"\bimport\s+(?:javax|jakarta)\.ejb\.", text))
        for offset, scope in class_scopes(text):

            def scoped_src(pos, offset=offset):
                return src(offset + pos)

            if ext == ".java":
                yield from java_facts(
                    scope, scoped_src, package[1] if package else "", ejb_import
                )
            yield from route_facts(scope, ext, scoped_src)
    else:
        yield from route_facts(text, ext, src)
    for m in re.finditer(
        r"(?i)(?:\b(?:(?:axios|restTemplate|httpService|httpClient|webClient)\.(get|post|put|delete|patch)(?:ForObject|ForEntity)?|fetch|WebClient\.create|baseUrl)\s*\(\s*|\baxios\.create\(\s*\{\s*baseURL:\s*)([^,;\n)]+)",
        text,
    ):
        if m[2].strip():
            method = (m[1] or "HTTP").upper()
            if m[0].startswith("fetch"):
                tail = text[m.end() : m.end() + 500].lstrip()
                if tail.startswith(")"):
                    method = "GET"
                elif verb := re.match(
                    r""",\s*\{[^{}]*?\bmethod\s*:\s*["'](get|post|put|delete|patch)["']""",
                    tail,
                    re.IGNORECASE,
                ):
                    method = verb[1].upper()
            yield fact(
                "call",
                src(m.start()),
                target=java_url(text, m)
                if ext in {".java", ".kt"}
                else expression(m[2]),
                method=method,
            )
    patterns = [
        (
            "topic",
            "consume",
            r"@KafkaListener\s*\([^)]*?topics?\s*=\s*[\[{]?\s*|@(?:EventPattern|MessagePattern)\(\s*|\.subscribe\(\s*\{\s*topic:\s*",
        ),
        (
            "topic",
            "publish",
            r"(?:kafkaTemplate|kafkaProducer)\.send\(\s*|producer\.send\(\s*\{\s*topic:\s*",
        ),
        (
            "queue",
            "consume",
            r"@RabbitListener\s*\([^)]*?queues\s*=\s*[\[{]?\s*|channel\.consume\(\s*",
        ),
        (
            "queue",
            "publish",
            r"(?:rabbitTemplate\.convertAndSend|channel\.sendToQueue)\(\s*",
        ),
    ]
    for kind, op, pattern in patterns:
        for m in re.finditer(pattern, text):
            arg = text[m.end() :].split("\n")[0]
            if "convertAndSend" in m[0] and arg.count(",") >= 2:
                arg = arg.split(",", 1)[1].strip()
            yield fact(kind, src(m.start()), op=op, target=expression(arg))
    for m in re.finditer(
        r"(?i)\b(?:redis(?:Template|Client)?|cache)(?:\.opsForValue\(\))?\.(get|set|hget|hset|delete|del)\(|@(Cacheable|CachePut|CacheEvict)\b",
        text,
    ):
        yield fact(
            "cache",
            src(m.start()),
            op="read" if (m[1] or "").lower().endswith("get") else "write",
        )
        if m[2] == "Cacheable":
            yield fact("cache", src(m.start()), op="read")
    for m in re.finditer(
        r"""(?is)["'`]((?:select|insert|delete|update|with)\s+[^"'`]+)["'`]""", text
    ):
        yield from sql_access(m[1], src(m.start()))
    for m in re.finditer(
        r"(?i)\bprisma\.(\w+)\.(find\w*|count|create\w*|delete\w*|update\w*|upsert)\(",
        text,
    ):
        yield fact(
            "model_access",
            src(m.start()),
            name=m[1],
            op="read" if m[2].startswith(("find", "count")) else "write",
        )
    # Resolve all annotations on a class together. JPA @Entity(name=...)
    # names a query entity, while @Table overrides the physical table.
    headers = list(
        re.finditer(
            r"@(?:Table|Entity)\b(?:\s*\((?:[^()]|\([^()]*\))*\))?|\bclass\s+\w+",
            text,
        )
    )
    annotations = {}
    for i, header in enumerate(headers):
        if header[0].startswith("@"):
            if not annotations:
                start = header.start()
            annotations[header[0].split("(")[0].strip()] = header[0]
            continue
        if not annotations:
            continue
        model = header[0].split()[1]
        entity = annotations.get("@Entity", "")
        table = annotations.get("@Table", "")
        annotations.clear()
        named_table = re.search(r"\b(?:name|tableName)\s*[:=]\s*" + QUOTED, table)
        named_entity = re.search(r"\bname\s*[:=]\s*" + QUOTED, entity)
        if ext not in (".java", ".kt"):
            named_table = named_table or re.search(r"\(\s*" + QUOTED, table)
            named_table = (
                named_table or named_entity or re.search(r"\(\s*" + QUOTED, entity)
            )
        table_name = (
            named_table[1]
            if named_table
            else named_entity[1]
            if named_entity
            else model
        )
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        block = text[header.end() : end]
        fields = {}
        for c in re.finditer(
            r"(?m)((?:@(?:Id|Column|PrimaryGeneratedColumn|PrimaryColumn)(?:\([^)]*\))?\s*)+)(?:(?:private|protected|public|final|val|var)\s+)*(\w+)[?!]?(?:\s*:\s*|\s+)(\w+)",
            block,
        ):
            annotation = c[1]
            named = re.search(r"name\s*[:=]\s*" + QUOTED, annotation)
            name, dtype = (c[3], c[2]) if ext == ".java" else (c[2], c[3])
            if name in ("class", "public"):
                continue
            fields[named[1] if named else name] = field(
                dtype,
                bool(re.search(r"nullable\s*[:=]\s*false", annotation)),
                ["PK"] if "@Id" in annotation or "@Primary" in annotation else [],
            )
        yield fact(
            "orm",
            src(start),
            name=table_name,
            model=model,
            implicit=not named_table,
            links=annotated_links(block, ext),
            fields=fields,
        )
    for m in re.finditer(
        r"(?:sequelize\.define\(|@Document\(\s*(?:collection\s*=\s*)?)" + QUOTED, text
    ):
        yield fact(
            "collection" if "Document" in m[0] else "orm",
            src(m.start()),
            name=m[1],
            fields={},
            model=m[1],
        )


def extract(path, text):
    if path.name in DESCRIPTORS:
        facts = descriptor_facts(path, text)
    elif path.suffix in VIEWS:
        facts = view_facts(path, text)
    elif path.suffix == ".py":
        facts = python_facts(text, path)
    elif path.suffix in LANGS.keys() | {".proto", ".prisma"}:
        facts = other_facts(text, path)
    else:
        return []
    output = []
    for f in facts:
        # Never retain raw URI userinfo, query strings, headers or literal cache values.
        for key in ("value", "target", "endpoint", "path"):
            if key not in f:
                continue
            v = f[key].split("?", 1)[0].split("#", 1)[0]
            if "://" in v and "${" not in v:
                scheme, host, p = address(v)
                v = scheme + "://" + host + p
            if "@" in v and "://" in v:
                v = "${unknown}"
            f[key] = v[:180]
        if any(
            SECRET.search(str(f.get(k, "")))
            for k in ("value", "target", "endpoint", "name", "path")
        ):
            continue
        output.append(f)
    return output
