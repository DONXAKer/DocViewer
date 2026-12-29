import re
from collections import defaultdict

from .adapters import DOCUMENT_ADAPTERS, project_facts
from .code import LANGS, QUOTED, extract, parser
from .common import SECRET, address, clean, digest, dump, load, save, slug, yml
from .discovery import KAFKA_BROKERS, discover, files, identity, scan_config
from .enterprise import DESCRIPTORS, VIEWS, resolve_servlets
from .model_bindings import resolve_accesses
from .proxy import proxy_rewrite_target, proxy_routes, proxy_target
from .review import Review
from .schema import migration, schema, sqlglot
from .service_analysis import analyze_services

ENGINES = {
    "postgres": "PostgreSQL",
    "postgresql": "PostgreSQL",
    "mysql": "MySQL",
    "mariadb": "MariaDB",
    "oracle": "Oracle",
    "oracleoci": "Oracle",
    "sqlserver": "SQL Server",
    "sqlite": "SQLite",
    "mongodb": "MongoDB",
    "mongodb+srv": "MongoDB",
    "redis": "Redis",
    "rediss": "Redis",
    "amqp": "RabbitMQ",
    "amqps": "RabbitMQ",
}


def resolve(value, cfg):
    def replace(m):
        key, default = m.groups()
        return cfg.get(
            key,
            cfg.get(
                key.upper().replace(".", "_"), default if default is not None else m[0]
            ),
        )

    for _ in range(6):
        expanded = re.sub(r"\$\{([\w.-]+)(?::[-]?([^}]*))?\}", replace, str(value))
        if expanded == value:
            break
        value = expanded[:1000]
    return value


def settings(group, configs, env):
    cfg = {}
    for p in configs:
        if p in group:
            cfg.update(configs[p])
    if env:
        cfg.update(
            {
                k: str(v)
                for k, v in env.items()
                if v is not None and not SECRET.search(k)
            }
        )
    for p, text in group.items():
        if p.name == "Dockerfile":
            for m in re.finditer(
                r"""(?im)^\s*ENV\s+(\w+)\s*=\s*["']?(https?://[\w.:-]+(?:/[\w./-]*)?)["']?\s*$""",
                text,
            ):
                if not SECRET.search(m[1] + m[2]):
                    cfg.setdefault(m[1], m[2])
        if p.suffix in {".java", ".kt"}:
            for m in re.finditer(
                r'@ConfigurationProperties\(\s*(?:prefix\s*=\s*)?"([\w.-]+)"\s*\)[^{};]{0,300}?\bclass\s+(\w+)',
                text,
            ):
                for key in list(cfg):
                    if key.startswith(m[1] + "."):
                        cfg.setdefault(m[2].lower() + key[len(m[1]) :], cfg[key])
    for p, text in group.items():
        if p.suffix not in LANGS.keys() | {".py"}:
            continue
        if p.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
            for m in re.finditer(
                r"(?m)^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*(?::\s*string\s*)?=\s*"
                r"(?:(?:import\.meta\.|\(import\.meta\s+as\s+[^)\n]+\)\.|process\.)?env\.(\w+)\s*(?:\|\||\?\?)\s*)?"
                + QUOTED,
                text,
            ):
                if not SECRET.search(m[1]) and not SECRET.search(m[2] or ""):
                    cfg.setdefault(m[1], cfg.get(m[2]) or m[3])
        for match in re.finditer(
            r"(?m)^\s*(?:(?:private|public|final|static|String|val|var|const|let|export)\s+)*(\w+)\s*=\s*"
            + QUOTED,
            text,
        ):
            if not SECRET.search(match[1]):
                cfg.setdefault(match[1], match[2])
        for m in re.finditer(
            r"""@Value\(["'](\$\{[^}]+\})["']\)\s*(?:(?:private|String|final|val|var)\s+)*(\w+)""",
            text,
        ):
            cfg[m[2]] = m[1]
    # Spring relaxed binding maps getRestTemplatePath().getUrl() to rest-template-path.url.
    aliases = defaultdict(set)
    for k, v in cfg.items():
        if "." in k:
            aliases[re.sub(r"[-_]", "", ".".join(k.split(".")[-2:])).lower()].add(v)
    for k, values in aliases.items():
        if len(values) == 1:
            cfg.setdefault(k, next(iter(values)))
    return {k: resolve(v, cfg) for k, v in cfg.items() if not SECRET.search(k)}


def analyze(root, out, home, state, args, warnings):
    progress = getattr(args, "progress", None)
    sources = dict(files(root, {out, home}, warnings, progress))
    if progress:
        progress("Разбор конфигурации", f"Прочитано файлов · {len(sources)}")
    cfgs, compose, contracts, container_names = scan_config(
        sources, args.profile, warnings, progress
    )
    groups = discover(sources, compose, root, warnings)
    previous = load(state / "scan-state.json") if args.incremental else {}
    cache = {}
    services = {}
    aliases = defaultdict(set)
    copies = defaultdict(list)
    hits = 0
    try:
        from rich.progress import track
    except ImportError:

        def track(items, **kwargs):
            return items

    if not sqlglot:
        warnings.append("SQLGlot недоступен. Использован ограниченный разбор SQL")
    for ext in {p.suffix for p in sources} & LANGS.keys():
        if not parser(ext):
            warnings.append(f"{ext} — Tree-sitter недоступен, использованы шаблоны")
    total = sum(len(group) for group in groups.values())
    done = 0
    for group_index, (path, group) in enumerate(
        track(
            groups.items(), description="Анализ проектов", disable=args.non_interactive
        )
    ):
        shared_facts = list(project_facts(path, group))
        for p, t in group.items():
            if progress:
                progress("Анализ файлов", str(p), done, total)
            done += 1
            shared_facts.extend(
                {
                    **op,
                    "source": f"{p}:1",
                    "value": clean(op.get("value", op.get("channel", ""))),
                }
                for op in contracts[p]
            )
            if migration(p, t):
                continue
            if p.name not in DESCRIPTORS and p.suffix not in LANGS.keys() | VIEWS | {
                ".py",
                *DOCUMENT_ADAPTERS,
                ".proto",
                ".prisma",
            }:
                continue
            stamp = digest(
                [
                    "v23",
                    t,
                    bool(parser(p.suffix)) if p.suffix in LANGS else False,
                    bool(sqlglot),
                ]
            )
            cached = previous.get(str(p), {})
            if cached.get("hash") == stamp:
                rows = cached["facts"]
                hits += 1
            else:
                try:
                    rows = extract(p, t)
                except (ValueError, SyntaxError, RecursionError, TypeError):
                    warnings.append(f"{p} — не удалось разобрать код")
                    continue
            cache[str(p)] = {"hash": stamp, "facts": rows}
            shared_facts.extend(rows)
        source_hashes = sorted(
            (str(p.relative_to(path)), cache[str(p)]["hash"])
            for p in group
            if str(p) in cache and p.suffix in LANGS.keys() | {".py"}
        )
        if source_hashes:
            copies[digest(source_hashes)].append(str(path))
        shared_facts = resolve_servlets(shared_facts)
        bases = {
            f["value"].strip("/") for f in shared_facts if f["kind"] == "rest_base"
        }
        if len(bases) > 1:
            warnings.append(
                f"{path} — несколько @ApplicationPath, маршруты указаны без префикса"
            )
        base = next(iter(bases)) if len(bases) == 1 else ""
        variants = compose.get(path) or {"": ({}, None)}
        for deployment, (env, config_path) in variants.items():
            cfg = settings(group, cfgs, env)
            sid, name, tech = identity(path, group, cfg, deployment, root)
            if len(variants) > 1:
                sid, name = slug(deployment), clean(deployment)
            if sid in services:
                warnings.append(f"{path} — повтор идентификатора {sid}")
                sid += "-" + digest([str(path), deployment])[:7]
            port = cfg.get("server.port") or cfg.get("SERVER_PORT")
            if port and port.isdigit():
                for local in ("localhost", "127.0.0.1"):
                    aliases[slug(local + ":" + port)].add(sid)
            for alias in (path.name, sid, name, deployment):
                if alias:
                    aliases[slug(alias)].add(sid)
            # Schema resolution and route expansion modify facts per deployment.
            facts = [row.copy() for row in shared_facts]
            if base:
                for f in facts:
                    if f.get("jaxrs"):
                        f["value"] = f["value"].replace(" /", " /" + base + "/", 1)
            ns = args.db_schema or cfg.get(
                "spring.jpa.properties.hibernate.default_schema",
                cfg.get("DB_SCHEMA", "public"),
            )
            if not re.fullmatch(r"[A-Za-z0-9_][\w.-]{0,80}", ns):
                ns = "public"
            if progress:
                progress("Разбор схемы БД · проекты", name, group_index, len(groups))
            dbschema = schema(
                group, [f for f in facts if f["kind"] == "orm"], warnings, ns
            )
            facts = resolve_accesses(facts)
            readme = group.get(path / "README.md", "")
            title = next(
                (
                    clean(x.lstrip("# "))
                    for x in readme.splitlines()
                    if x.startswith("# ")
                ),
                "",
            )
            services[sid] = {
                "path": path,
                "group": group,
                "parsers": [
                    bool(sqlglot),
                    sorted(
                        {
                            p.suffix
                            for p in group
                            if p.suffix in LANGS and parser(p.suffix)
                        }
                    ),
                ],
                "env_sources": {k: str(config_path) for k in env},
                "cfg": cfg,
                "facts": facts,
                "schema": dbschema,
                "api": sorted({f["value"] for f in facts if f["kind"] == "endpoint"}),
                "spec": {
                    "id": sid,
                    "name": name,
                    "technology": tech,
                    "description": title,
                },
            }
    for paths in copies.values():
        if len(paths) > 1:
            warnings.append("Совпадают исходники приложений · " + ", ".join(paths))
    # Compose also names services that only specify image: (no build context).
    # Resolve exact container names against the discovered apps, never by prefix.
    known = {name: set(ids) for name, ids in aliases.items()}
    for service, container in container_names:
        aliases[service].update(known.get(container, ()))
        aliases[container].update(known.get(service, ()))
    save(state / "scan-state.json", dump(cache))
    print(f"Файлов {len(sources)} · приложений {len(services)} · из кеша {hits}")
    review = Review(state, home, args, warnings)
    result = {}
    evidence = []
    dbowners = defaultdict(list)
    for i, (sid, s) in enumerate(services.items()):
        if progress:
            progress("Связи сервисов", sid, i, len(services))
        assemble(
            sid,
            s,
            services,
            aliases,
            review,
            warnings,
            evidence,
            dbowners,
            cfgs,
        )
    analyze_services(
        services, state, args.incremental, progress, getattr(args, "workers", None)
    )
    for db, owners in dbowners.items():
        if len(owners) > 1:
            report = {
                sid: [t["name"] for t in entry["tables"]] for sid, entry in owners
            }
            owner = review.ask(
                owners[0][0], "owner", db, list(report), [db], report, manual=False
            )
            for sid, entry in owners:
                if sid == owner:
                    entry["owner"] = True
    for sid, s in services.items():
        result[sid + "/service.yaml"] = yml(s["spec"])
        evidence.append(
            {
                "service": sid,
                "kind": "folder",
                "value": str(s["path"]),
                "source": str(s["path"]),
                "origin": "static",
            }
        )
        result[sid + "/README.md"] = s["markdown"]
        for filename, text in s["diagrams"].items():
            result[sid + "/" + filename] = text
    return result, evidence, review


def assemble(sid, s, services, aliases, review, warnings, evidence, dbowners, cfgs):
    cfg = s["cfg"]
    spec = s["spec"]
    facts = s["facts"]
    db = s["schema"]
    prefix = str(s["path"])

    def record(kind, value, source, origin="static"):
        evidence.append(
            {
                "service": sid,
                "kind": kind,
                "value": value,
                "source": source,
                "origin": origin,
            }
        )

    config_sources = {
        k: str(p) for p, obj in cfgs.items() if p in s["group"] for k in obj
    }
    config_sources.update(s["env_sources"])
    databases = {}
    brokers = defaultdict(set)
    caches = set()
    connections = [
        (k, v, config_sources.get(k, prefix))
        for k, v in cfg.items()
        if re.search(
            "(?i)database|datasource|db_url|jdbc|mongo|kafka|redis|amqp|rabbit|broker|sqlalchemy",
            k,
        )
    ]
    connections.extend(
        ("", f["value"], f["source"]) for f in facts if f["kind"] == "connection"
    )
    for key, v, source in connections:
        if "$" in v:
            continue
        scheme, host, p = address(v)
        engine = ENGINES.get(scheme.split("+")[0])
        if SECRET.search(host) or SECRET.search(v) and not host:
            continue
        if not scheme and any(x in v for x in "@/?"):
            continue
        if engine in (
            "PostgreSQL",
            "MySQL",
            "MariaDB",
            "SQLite",
            "MongoDB",
            "Oracle",
            "SQL Server",
        ):
            name = p.split("/")[-1]
            if SECRET.search(name):
                continue
            dbid = slug(
                (host if host and engine != "SQLite" else sid) + "-" + (name or "db")
            )
            databases[dbid] = engine
            record("database", dbid, source)
        elif engine == "Redis" or re.search("(?i)redis[._]host$", key):
            caches.add(slug("redis-" + (host or v)))
        elif engine == "RabbitMQ" or re.search("(?i)rabbitmq[._]host$", key):
            brokers["queue"].add(slug("rabbit-" + (host or v)))
        elif KAFKA_BROKERS.search(key):
            endpoints = sorted({part.strip() for part in v.split(",") if part.strip()})
            if endpoints:
                brokers["topic"].add(slug("kafka-" + ",".join(endpoints)))
    if (
        cfg.get("DB_NAME")
        and cfg.get("DB_HOST")
        and not SECRET.search(cfg["DB_NAME"] + cfg["DB_HOST"])
        and not any(x in cfg["DB_HOST"] for x in "@/$")
    ):
        databases[slug(cfg["DB_HOST"] + "-" + cfg["DB_NAME"])] = ""
    pg_host = cfg.get("PG_HOST") or cfg.get("PGHOST")
    pg_name = cfg.get("POSTGRES_DB") or cfg.get("PGDATABASE")
    pg_port = cfg.get("PG_PORT") or cfg.get("PGPORT") or "5432"
    if (
        pg_host
        and pg_name
        and pg_port.isdigit()
        and re.fullmatch(r"[\w.-]+", pg_host + pg_name)
        and not SECRET.search(pg_host + pg_name)
    ):
        dbid = slug(f"{pg_host}-{pg_port}-{pg_name}")
        databases[dbid] = "PostgreSQL"
        record("database", dbid, config_sources.get("POSTGRES_DB", prefix))
    if any(v.startswith("jdbc:") for v in cfg.values()) and not databases:
        warnings.append(sid + " — адрес БД не разрешён")
    links = []
    messages = {"publish": [], "consume": []}
    accesses = defaultdict(set)
    cache_ops = set()
    groups = defaultdict(list)
    rewrites = []
    proxies = proxy_routes(s["group"], rewrites=rewrites)
    if s["api"]:
        spec["endpoints"] = s["api"]
    components = defaultdict(set)
    for f in facts:
        kind = f["kind"]
        if kind in {"view", "bean", "ejb", "servlet", "persistence", "contract"}:
            components[kind].add(f["value"])
            record(kind, f["value"], f["source"])
            continue
        if kind == "schedule":
            task = {
                "name": f["name"],
                "schedule": clean(resolve(f["schedule"], cfg)),
                "zone": clean(resolve(f["zone"], cfg)),
                "source": f["source"],
            }
            spec.setdefault("schedules", []).append(task)
            record(kind, task, f["source"])
        elif kind in {"integration", "telegram"}:
            link = {
                "external": f["resource"],
                "protocol": f["protocol"],
                "endpoint": f["value"],
                "direction": f.get("direction", "out"),
            }
            if link not in links:
                links.append(link)
            record(kind, link, f["source"])
        elif kind in ("call", "topic", "queue"):
            raw = f["target"]
            if f["source"].split(":")[0].endswith((".java", ".kt")):
                raw = re.sub(
                    r"\$\{([\w.]+)\}",
                    lambda m: (
                        "${" + m[1].lower() + "}"
                        if m[1].lower() in cfg and m[1] not in cfg
                        else m[0]
                    ),
                    raw,
                )
            value = resolve(raw, cfg)
            if f.get("client") == "RTK Query":
                endpoint = f["endpoint"]
                if endpoint.startswith(("http://", "https://")):
                    value = endpoint
                else:
                    value = value.rstrip("/") + "/" + endpoint.lstrip("/")
                f["endpoint"] = address(value)[2]
            if SECRET.search(value) or ("@" in value and "://" not in value):
                warnings.append(f["source"] + " — пропущено чувствительное значение")
                continue
            key = value
            if kind == "call":
                scheme, host, route = address(value)
                if (
                    not host
                    and value.startswith("/")
                    and (proxy := proxy_target(proxies, route))
                ):
                    host, config, snippet = proxy
                    f["proxy"] = host
                    f["via"] = list(dict.fromkeys([config, snippet]))
                # Production proxy rules can disambiguate identical development ports.
                if (
                    re.fullmatch(r"(?:localhost|127\.0\.0\.1):\d+", host)
                    and len(aliases.get(slug(host), set())) > 1
                    and route.startswith("/")
                    and (proxy := proxy_rewrite_target(rewrites, proxies, route))
                    and aliases.get(slug(proxy[0].split(":")[0]), set())
                    < aliases[slug(host)]
                    and len(aliases.get(slug(proxy[0].split(":")[0]), set())) == 1
                ):
                    host, config, snippet = proxy
                    f["proxy"] = host
                    f["via"] = list(dict.fromkeys([config, snippet]))
                if "@" in value and not host:
                    continue
                if "$" in host:
                    host = ""
                if host and "$" not in host:
                    key = host
                elif value.startswith("${"):
                    key = value.split("}")[0] + "}"
                elif value.startswith("/"):
                    key = "relative-url"
                f["route"] = (
                    f.get("endpoint") or (route if host else value.removeprefix(key))
                ).split("?")[0]
            if kind == "call" and (
                (key == "relative-url" and not proxies)
                or (
                    "." in key
                    and not aliases.get(slug(key))
                    and not aliases.get(slug(key.split(".")[0]))
                    and re.fullmatch(r"/[\w/-]+/\{\w+\}/[\w/-]+", f["route"])
                )
            ):
                # Infer only a unique published contract, never a partial URL.
                contract = f["method"] + " " + f["route"]
                matches = [
                    uid
                    for uid, other in services.items()
                    if contract in other["api"]
                    or contract + " (deprecated)" in other["api"]
                ]
                if key != "relative-url":
                    # An unrelated external host can expose the same API as a local service.
                    namespace = key.split(".")[0].lower()
                    matches = [
                        uid
                        for uid in matches
                        if namespace in {uid, *services[uid]["path"].parts}
                    ]
                if len(matches) == 1 and f["route"] not in {
                    "",
                    "/",
                    "/health",
                    "/status",
                }:
                    f["contract_target"] = matches[0]
                    key = "contract:" + contract
            groups[kind, key].append(f)
        elif kind in ("access", "model_access"):
            name = f["name"] if kind == "access" else None
            if name:
                full = db.full(name)
                if not full.rsplit(".", 1)[-1].strip():
                    warnings.append(
                        f["source"] + " — динамическое имя таблицы в SQL пропущено"
                    )
                    continue
                f["table"] = full
                accesses[full].add(f["op"])
                record("access", name + " " + f["op"], f["source"])
            else:
                warnings.append(f["source"] + " — не установлена таблица ORM")
        elif kind == "cache":
            cache_ops.add(f["op"])
            record(kind, f["op"], f["source"])
        elif kind in ("endpoint", "collection"):
            record(kind, f.get("value", f.get("name")), f["source"])
    for (kind, key), rows in groups.items():
        locations = sorted({f["source"] for f in rows})
        origin = "static"
        if kind == "call":
            host = key.split(":")[0].split(".")[0]
            candidates = aliases.get(slug(key), set()) or aliases.get(slug(host), set())
            internal = rows[0].get("contract_target") or (
                next(iter(candidates)) if len(candidates) == 1 else None
            )
            if internal == sid:
                continue
            result = internal
            if not internal:
                if (
                    "." in key
                    and re.fullmatch(r"[\w.-]+(?::\d+)?", key)
                    and not re.match(r"127\.|0\.0\.", key)
                    and not key.endswith(".local")
                ):
                    result = "external:" + slug(key)
                else:
                    options = sorted(x for x in services if x != sid)
                    context = {
                        "calls": sorted(
                            {f["method"] + " " + clean(f["route"]) for f in rows}
                        ),
                        "apis": {x: services[x]["api"] for x in options},
                    }
                    result = review.ask(
                        sid, kind, clean(key), options, locations, context
                    )
                    origin = "user"
            if not result:
                warnings.append(
                    f"{sid} — не определён адрес вызова {clean(key)} · {locations[0]}"
                )
                continue
            target = (
                {"external": slug(result[9:])}
                if result.startswith("external:")
                else {"service": slug(result)}
            )
            for f in rows:
                route = clean(f["route"].split("?")[0])
                link = dict(
                    **target,
                    protocol=f.get(
                        "protocol", "REST" if f["method"] != "HTTP" else "HTTP"
                    ),
                    endpoint=(f["method"] + " " + route).strip(),
                )
                if re.fullmatch(r"(?:localhost|127\.0\.0\.1):\d+", key) and internal:
                    link["description"] = "По локальному порту " + key
                    origin = "port"
                if f.get("contract_target"):
                    link["description"] = "По совпадению метода и пути API"
                    origin = "contract"
                if f.get("proxy"):
                    link["description"] = "Nginx → " + f["proxy"]
                    record(
                        "proxy",
                        {"host": f["proxy"], "route": route, "configs": f["via"]},
                        f["source"],
                    )
                f["internal_resource"] = (
                    "external:" + link["external"]
                    if "external" in link
                    else "service:" + link["service"]
                )
                if link not in links:
                    links.append(link)
                record(kind, link, f["source"], origin)
        else:
            channel = key
            if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,99}", key):
                channel = review.ask(sid, kind, clean(key), [], locations)
                origin = "user"
            if not channel:
                continue
            choices = sorted(brokers[kind])
            broker = (
                choices[0]
                if len(choices) == 1
                else review.ask(
                    sid,
                    "broker",
                    kind,
                    choices or ["kafka" if kind == "topic" else "rabbitmq"],
                    locations,
                )
            )
            if not broker:
                continue
            for f in rows:
                f["channel"] = channel
                f["broker"] = broker
                msg = {"broker": broker, kind: channel}
                if msg not in messages[f["op"]]:
                    messages[f["op"]].append(msg)
                record(f["op"], msg, f["source"], origin)
    spec["dependencies"] = links
    spec["messaging"] = messages
    if cache_ops:
        cache = (
            next(iter(caches))
            if len(caches) == 1
            else review.ask(
                sid, "cache", "redis", sorted(caches) or ["redis"], [prefix]
            )
        )
        if cache:
            operations = defaultdict(set)
            for f in facts:
                if f["kind"] == "cache":
                    operations[f.get("key", ""), f.get("ttl")].add(f["op"])
            spec["caches"] = [
                {"id": cache, "access": sorted(ops), "key": key, "ttl": ttl}
                for (key, ttl), ops in operations.items()
            ]
            for f in facts:
                if f["kind"] == "cache":
                    f["cache_id"] = cache
    if not databases and (db.tables or accesses):
        databases[slug(sid + "-db")] = ""
        warnings.append(sid + " — условная локальная БД, подключение не определено")
    main = next(iter(databases), None)
    if len(databases) > 1 and (db.tables or accesses):
        main = review.ask(
            sid,
            "database",
            "schema",
            sorted(databases),
            [prefix],
            sorted(db.tables),
            manual=False,
        )
    for (child, column, parent), source in db.logical.items():
        record("orm", child + "." + column + " -> " + parent, source, "orm")
    for table, cols in db.tables.items():
        record("table", table, db.sources[table])
        for column in cols:
            if (
                not column.endswith("_id")
                or (table, column) in db.refs
                or any(t == table and c == column for t, c, _ in db.logical)
            ):
                continue
            base = column[:-3]
            candidates = [
                x
                for x in db.tables
                if x.rsplit(".", 1)[1] in (base, base + "s") and x != table
            ]
            if candidates:
                dest = review.ask(
                    sid,
                    "logical_relation",
                    table + "." + column,
                    candidates,
                    [db.sources[table]],
                    manual=False,
                )
                if dest:
                    db.relations.append((dest, table, "|o..o{", "[LOGICAL] " + column))
                    record(
                        "logical_relation",
                        table + "." + column + " -> " + dest,
                        db.sources[table],
                        "user",
                    )
    spec["databases"] = []
    s["diagrams"] = {}
    for dbid, engine in databases.items():
        namespaces = (
            sorted({t.rsplit(".", 1)[0] for t in set(db.tables) | set(accesses)})
            if dbid == main
            else []
        )
        for ns in namespaces or [db.default]:
            entry = {"id": dbid, "engine": engine, "schema": ns, "tables": []}
            if dbid == main:
                for t, ops in sorted(accesses.items()):
                    if t.rsplit(".", 1)[0] == ns:
                        entry["tables"].append(
                            {"name": t.rsplit(".", 1)[1], "access": sorted(ops)}
                        )
                if any(t.rsplit(".", 1)[0] == ns for t in db.tables):
                    filename = (
                        "database.puml"
                        if len(namespaces) == 1
                        else "database-" + slug(ns) + ".puml"
                    )
                    entry["diagram"] = filename
                    s["diagrams"][filename] = db.diagram(ns)
            spec["databases"].append(entry)
            dbowners[dbid + ":" + ns].append((sid, entry))
    if not spec["description"]:
        spec["description"] = (
            review.ask(
                sid,
                "description",
                sid,
                [],
                [prefix],
                {
                    "api": s["api"],
                    "technology": spec["technology"],
                    "tables": sorted(db.tables),
                },
            )
            or ""
        )
    modules = defaultdict(set)
    for f in facts:
        if f["kind"] == "endpoint":
            path = f["source"].split(":", 1)[0].replace("\\", "/")
            path = re.split(r"(?:^|/)src/main/(?:(?:java|kotlin)/)?", path, 1)[-1]
            module = ".".join(path.split("/")[:-1][:3]) or "(корень)"
            modules[module].add(f["value"])
    module_rows = []
    for module, routes in sorted(modules.items(), key=lambda item: -len(item[1])):
        deprecated = sum(route.endswith(" (deprecated)") for route in routes)
        row = f"{module} — эндпоинтов {len(routes)}"
        module_rows.append(row + (f" · устаревших {deprecated}" if deprecated else ""))

    sections = {
        "Каталог приложения": [prefix],
        "Технологии": list(spec["technology"].values()),
        "API и контракты": [*s["api"], *sorted(components["contract"])],
        "Модули и домены": module_rows,
        "Представления и действия JSF": sorted(components["view"]),
        "Управляемые бины JSF и CDI": sorted(components["bean"]),
        "Сервлеты": sorted(components["servlet"]),
        "EJB": sorted(components["ejb"]),
        "Контексты JPA": sorted(components["persistence"]),
        "Задачи по расписанию": [
            " · ".join(
                filter(
                    None, (task["name"], task["schedule"], task["zone"], task["source"])
                )
            )
            for task in spec.get("schedules", [])
        ],
        "Входящие события": [
            d["endpoint"] for d in links if d.get("direction") == "in"
        ],
        "Вызовы": [
            str(d.get("service", d.get("external"))) + " · " + d["endpoint"]
            for d in links
            if d.get("direction") != "in"
        ],
        "Таблицы и операции": [
            t + " " + ", ".join(sorted(accesses[t]))
            for t in sorted(set(db.tables) | set(accesses))
        ],
        "Индексы и комментарии": db.notes,
        "Коллекции": [f["name"] for f in facts if f["kind"] == "collection"],
        "Сообщения": [
            op + " · " + d["broker"] + " · " + (d.get("topic") or d.get("queue"))
            for op, items in messages.items()
            for d in items
        ],
        "Кеши": [
            c["id"] + " " + ", ".join(c["access"]) for c in spec.get("caches", [])
        ],
    }
    s["markdown"] = (
        "\n\n".join(
            "### " + title + "\n\n" + "\n".join("- " + clean(v) for v in values)
            for title, values in sections.items()
            if values
        )
        + "\n"
    )
