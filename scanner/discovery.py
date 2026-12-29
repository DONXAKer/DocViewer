import json
import os
import re
import tomllib
from collections import defaultdict
from pathlib import Path

import yaml

from app.format import OUTPUT

from .adapters import DEPLOYMENTS, DOCUMENT_ADAPTERS
from .common import SECRET, clean, digest, slug
from .enterprise import VIEWS, enterprise_stack, persistence_urls, xml_root

IGNORE = {
    ".git",
    ".idea",
    ".gradle",
    ".next",
    ".venv",
    "venv",
    "vendor",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "out",
    "target",
    "bin",
    "obj",
    "test",
    "tests",
    "__tests__",
    "__pycache__",
    "generated",
    "generated-sources",
    OUTPUT,
    "fixtures",
    "mocks",
    "examples",
    "samples",
    "site-packages",
}
MARKERS = {
    *DEPLOYMENTS,
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "setup.py",
    "Pipfile",
    "Dockerfile",
    "go.mod",
    "Cargo.toml",
    "composer.json",
    "Gemfile",
}
SUFFIX = VIEWS | {
    *DOCUMENT_ADAPTERS,
    ".java",
    ".kt",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".py",
    ".sql",
    ".prisma",
    ".xml",
    ".yaml",
    ".yml",
    ".properties",
    ".toml",
    ".json",
    ".puml",
    ".proto",
    ".conf",
    ".csproj",
    ".go",
    ".cs",
    ".php",
    ".rs",
    ".rb",
    ".graphql",
}
KAFKA_BROKERS = re.compile(r"(?i)kafka.*(?:servers|brokers)$")
COMPOSE = {"compose", "docker-compose"}
ENTRY = re.compile(
    r"@SpringBootApplication|runApplication<|SpringApplication\.run|\b(?:FastAPI|Flask)\s*\(|DJANGO_SETTINGS_MODULE|NestFactory\.create|\bexpress\s*\(|\b(?:app|server)\.listen\("
)


def candidates(root, exclude, progress):
    ignore = root / ".docviewerignore"
    patterns = []
    if not ignore.is_symlink() and ignore.is_file():
        patterns = [
            line.strip().rstrip("/")
            for line in ignore.read_text(encoding="utf-8-sig").splitlines()
            if line.strip().strip("/") and not line.lstrip().startswith("#")
        ]

    def ignored(path):
        return any(path.relative_to(root).match(pattern) for pattern in patterns)

    for base, dirs, names in os.walk(root):
        folder = Path(base)
        if progress:
            progress("Поиск файлов", str(folder.relative_to(root)))
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in IGNORE
            and not ignored(folder / d)
            and not (folder / d).is_symlink()
            and (folder / d) not in exclude
            and not (folder / d / ".docviewer-scan").exists()
        )
        for name in sorted(names):
            p = folder / name
            if name.startswith(".") and name not in {".env.example", ".env.sample"}:
                continue
            if (
                name
                not in MARKERS
                | {"README.md", ".env.example", ".env.sample", "entrypoint.sh"}
                and p.suffix not in SUFFIX
            ):
                continue
            if (
                ignored(p)
                or p.is_symlink()
                or not p.is_file()
                or SECRET.search(name)
                or re.search(
                    r"(?:\.min\.|\.test\.|\.spec\.|Test\.|_test\.|^test_|lock\.json|\.d\.ts$)",
                    name,
                )
            ):
                continue
            yield p


def source_stamp(root, exclude, progress=None):
    """Match the scanner's input set without reading source contents on each poll."""
    entries = []
    for path in candidates(root, exclude, progress):
        info = path.stat()
        entries.append(
            (path.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns)
        )
    return digest(entries)


def files(root, exclude, warnings, progress=None):
    paths = list(candidates(root, exclude, progress))
    for i, p in enumerate(paths):
        if progress:
            progress("Чтение файлов", str(p.relative_to(root)), i, len(paths))
        if p.is_symlink() or not p.resolve().is_relative_to(root):
            continue
        try:
            if p.stat().st_size > 4 * 1024**2:
                warnings.append(f"{p.relative_to(root)} — больше 4 МиБ")
                continue
            text = p.read_text(encoding="utf-8-sig")
            if "\x00" not in text:
                yield p.relative_to(root), text
        except (OSError, UnicodeError):
            warnings.append(f"{p.relative_to(root)} — не удалось прочитать")


def flatten(obj, prefix=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from flatten(v, (prefix + "." + str(k)).strip("."))
    elif isinstance(obj, list):
        if KAFKA_BROKERS.search(prefix) and all(isinstance(v, str) for v in obj):
            if obj and not SECRET.search(prefix):
                yield prefix, ",".join(obj)
            return
        for i, v in enumerate(obj):
            yield from flatten(v, f"{prefix}.{i}")
    elif obj is not None and not SECRET.search(prefix):
        yield prefix, str(obj)


def configs(path, text, profile):
    if path.name.startswith("application-") and path.stem != "application-" + profile:
        return
    if path.name == "persistence.xml":
        yield {}, dict(persistence_urls(path, text))
    elif path.suffix in (".yml", ".yaml"):
        if re.search(r"(?:^|\s)\*[a-zA-Z_]", text):
            raise ValueError()
        for data in yaml.safe_load_all(text):
            if not isinstance(data, dict):
                continue
            flat = dict(flatten(data))
            active = flat.get("spring.config.activate.on-profile") or flat.get(
                "spring.profiles"
            )
            if active and profile not in active.split(","):
                continue
            yield data, flat
    elif path.suffix == ".properties" or path.name.startswith(".env."):
        yield {}, dict(re.findall(r"(?m)^\s*([\w.-]+)\s*[:=]\s*([^\n]*)", text))
    elif path.suffix == ".json" and path.name != "package.json":
        data = json.loads(text)
        if isinstance(data, dict):
            yield data, dict(flatten(data))
    elif path.suffix == ".toml" and path.name != "pyproject.toml":
        yield {}, dict(flatten(tomllib.loads(text)))


def contract_description(*values):
    parts = []
    for value in values:
        if not isinstance(value, dict):
            continue
        for key in ("summary", "description"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                parts.append(clean(text))
    return "\n".join(dict.fromkeys(parts))[:4000]


def scan_config(sources, profile, warnings, progress=None):
    config = defaultdict(dict)
    compose = defaultdict(dict)
    container_names = set()
    contracts = defaultdict(list)
    paths = sorted(sources, key=lambda p: (p.stem == "application-" + profile, str(p)))
    for i, path in enumerate(paths):
        if progress:
            progress("Разбор конфигурации", str(path), i, len(paths))
        try:
            for data, flat in configs(path, sources[path], profile):
                if "openapi" in data or "swagger" in data or "asyncapi" in data:
                    for url, ops in (data.get("paths") or {}).items():
                        if not isinstance(ops, dict):
                            continue
                        for method, operation in ops.items():
                            if method.lower() in ("get", "put", "post", "patch", "delete"):
                                contracts[path].append(
                                    {
                                        "kind": "endpoint",
                                        "value": method.upper() + " " + url,
                                        "description": contract_description(operation),
                                    }
                                )
                    for channel, definition in (data.get("channels") or {}).items():
                        if not isinstance(definition, dict):
                            continue
                        operations = [
                            (action, definition[action])
                            for action in ("publish", "subscribe")
                            if isinstance(definition.get(action), dict)
                        ] or [("subscribe", definition)]
                        for action, operation in operations:
                            contracts[path].append(
                                {
                                    "kind": "topic",
                                    "op": "publish" if action == "publish" else "consume",
                                    "channel": channel,
                                    "target": channel,
                                    "description": contract_description(definition, operation),
                                }
                            )
                    continue
                if path.stem in COMPOSE or (
                    "services" in data and path.stem.startswith("docker-compose")
                ):
                    for name, spec in (data.get("services") or {}).items():
                        if not isinstance(spec, dict):
                            continue
                        container = spec.get("container_name")
                        if isinstance(container, str) and re.fullmatch(
                            r"[\w.-]+", container
                        ):
                            container_names.add((slug(name), slug(container)))
                        build = spec.get("build")
                        if isinstance(build, dict):
                            build = build.get("context", ".")
                        if not isinstance(build, str):
                            continue
                        rel = Path(os.path.normpath(path.parent / build))
                        if rel.is_absolute() or ".." in rel.parts:
                            continue
                        env = spec.get("environment") or {}
                        if isinstance(env, list):
                            env = dict(x.split("=", 1) for x in env if "=" in x)
                        compose[rel][str(name)] = (env, path)
                    continue
                if data.get("kind") in ("Deployment", "StatefulSet"):
                    name = flat.get("metadata.name")
                    if name:
                        env = {
                            v: flat.get(k[:-4] + "value", "")
                            for k, v in flat.items()
                            if ".env." in k and k.endswith(".name")
                        }
                        compose[path.parent / name].setdefault(name, (env, path))
                    continue
                if "databaseChangeLog" not in data and not data.get("kind"):
                    config[path].update(flat)
        except (ValueError, TypeError, yaml.YAMLError, RecursionError, AttributeError):
            warnings.append(f"{path} — конфигурация разобрана не полностью")
    return config, compose, contracts, container_names


def discover(sources, compose, root, warnings):
    docker_apps = {
        parent
        for p in sources
        if p.suffix
        in VIEWS
        | {
            ".java",
            ".kt",
            ".py",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".go",
            ".cs",
            ".rs",
            ".php",
            ".rb",
            ".sql",
            ".prisma",
        }
        for parent in p.parents
    }
    # Image-only deployments can still identify a service by name or port.
    docker_apps.update(
        p.parent
        for p, t in sources.items()
        if p.stem in COMPOSE
        or (p.stem == "application" and re.search(r"(?m)^\s*server\.port\s*[:=]", t))
    )
    markers = {
        p.parent
        for p in sources
        if p.name in MARKERS - {"Dockerfile"}
        or p.suffix == ".csproj"
        or (p.name == "Dockerfile" and p.parent in docker_apps)
    }
    explicit = {d for d in compose if any(p.is_relative_to(d) for p in sources)}
    candidates = markers | explicit
    runnable = set(explicit) | {p.parent for p in sources if p.name in DEPLOYMENTS}
    for p, t in sources.items():
        if p.suffix not in {
            ".java",
            ".kt",
            ".py",
            ".ts",
            ".js",
            ".mjs",
            ".cjs",
        } or not ENTRY.search(t):
            continue
        parent = next((x for x in p.parents if x in candidates), None)
        if parent is None:
            parent = (
                Path(*p.parts[: p.parts.index("src")]) if "src" in p.parts else p.parent
            )
        runnable.add(parent)
    for p, t in sources.items():
        if p.name == "pom.xml" and re.search(
            r"<packaging>\s*(?:war|ejb)\s*</packaging>", t
        ):
            runnable.add(p.parent)
        if p.name in {"web.xml", "faces-config.xml"} and p.parent.name == "WEB-INF":
            owner = next((d for d in p.parents if d in candidates), None)
            if owner is None:
                owner = (
                    Path(*p.parts[: p.parts.index("src")])
                    if "src" in p.parts
                    else p.parent.parent
                )
            runnable.add(owner)
        if p.name == "Dockerfile" and p.parent in docker_apps:
            runnable.add(p.parent)
        if p.name == "package.json" and re.search(r'"(?:start|dev)"\s*:', t):
            runnable.add(p.parent)
    # Separate leaf applications even when a workspace root has its own start script.
    for d in markers:
        if (
            not any(other != d and other.is_relative_to(d) for other in markers)
            and any(
                p.is_relative_to(d)
                and p.suffix
                in {
                    ".ts",
                    ".tsx",
                    ".js",
                    ".jsx",
                    ".py",
                    ".cs",
                    ".go",
                    ".rs",
                    ".kt",
                    ".java",
                    ".php",
                    ".rb",
                }
                for p in sources
            )
            and (
                (root / d / ".git").exists()
                or any(
                    (d / name) in sources
                    for name in (
                        "package.json",
                        "pyproject.toml",
                        "go.mod",
                        "Cargo.toml",
                        "composer.json",
                    )
                )
            )
        ):
            runnable.add(d)
    for d in markers:
        if not any(
            d.is_relative_to(a) or a.is_relative_to(d)
            for a in runnable | {x for x in markers if x != d and x.is_relative_to(d)}
        ) and any(
            p.is_relative_to(d) and p.suffix in SUFFIX - {".json", ".toml", ".xml"}
            for p in sources
        ):
            runnable.add(d)
    # A standalone repository next to an application may only contain migrations.
    for p in sources:
        if p.suffix not in {
            ".sql",
            ".prisma",
            ".puml",
            ".py",
            ".java",
            ".kt",
            ".js",
            ".ts",
            ".go",
            ".rs",
            ".cs",
        }:
            continue
        if any(parent in runnable for parent in p.parents):
            continue
        repo = next(
            (
                parent
                for parent in p.parents
                if parent != Path(".") and (root / parent / ".git").exists()
            ),
            None,
        )
        if repo is not None and not any(d.is_relative_to(repo) for d in runnable):
            runnable.add(repo)
    if not runnable and any(
        p.suffix in VIEWS | {".sql", ".puml", ".prisma"} for p in sources
    ):
        runnable.add(Path("."))
    if not runnable and any(
        p.suffix
        in (".java", ".kt", ".py", ".ts", ".js", ".go", ".rs", ".cs", ".php", ".rb")
        for p in sources
    ):
        runnable.add(Path("."))
    if not runnable:
        raise ValueError("Не найдено приложений или схем БД")
    groups = {d: {} for d in sorted(runnable)}
    for p, t in sources.items():
        owner = next((d for d in p.parents if d in groups), None)
        if owner is not None:
            groups[owner][p] = t
    return groups


def stack_versions(files):
    found = []

    def add(name, version):
        if version and "$" not in str(version):
            found.append(f"{name} {version}")

    packages = {
        "react": "React",
        "@nestjs/core": "NestJS",
        "express": "Express",
        "typescript": "TypeScript",
        "prisma": "Prisma",
        "sequelize": "Sequelize",
        "typeorm": "TypeORM",
    }
    for path, text in files.items():
        if path.name == "package.json":
            try:
                data = json.loads(text)
                dependencies = {
                    **data.get("devDependencies", {}),
                    **data.get("dependencies", {}),
                }
                for package, name in packages.items():
                    add(name, dependencies.get(package))
                add("Node.js", data.get("engines", {}).get("node"))
            except (ValueError, TypeError, AttributeError):
                pass
        elif path.name == "requirements.txt":
            for match in re.finditer(
                r"(?im)^\s*(fastapi|django|flask|sqlalchemy)(?:\[[^\]]+\])?\s*([<>=!~]=?)\s*([\w.*-]+)",
                text,
            ):
                name = {
                    "fastapi": "FastAPI",
                    "django": "Django",
                    "flask": "Flask",
                    "sqlalchemy": "SQLAlchemy",
                }[match[1].lower()]
                add(name, match[2] + match[3])
        elif path.name in {"build.gradle", "build.gradle.kts"}:
            match = re.search(
                r"id\s+['\"]org\.springframework\.boot['\"]\s+version\s+['\"]([^'\"]+)",
                text,
            )
            if match:
                add("Spring Boot", match[1])
            match = re.search(
                r"(?:sourceCompatibility|targetCompatibility)\s*=\s*(?:JavaVersion\.VERSION_)?['\"]?(\d+(?:\.\d+)?)",
                text,
            )
            if match:
                add("Java", match[1])
        elif path.name == "pom.xml":
            try:
                root = xml_root(text)
                for tag in (
                    "java.version",
                    "maven.compiler.release",
                    "maven.compiler.source",
                ):
                    value = root.findtext(".//{*}" + tag)
                    if value:
                        add("Java", value.strip())
                        break
                parent = root.find("{*}parent")
                if (
                    parent is not None
                    and parent.findtext("{*}artifactId") == "spring-boot-starter-parent"
                ):
                    add("Spring Boot", parent.findtext("{*}version", "").strip())
            except ValueError:
                pass
        elif path.name == "pyproject.toml":
            try:
                add(
                    "Python",
                    tomllib.loads(text).get("project", {}).get("requires-python"),
                )
            except (ValueError, TypeError, AttributeError):
                pass
    return ", ".join(dict.fromkeys(found))


def identity(path, files, cfg, deployment, root):
    name = cfg.get("spring.application.name") or cfg.get("SPRING_APPLICATION_NAME")
    name = name or deployment
    try:
        if not name and path / "package.json" in files:
            name = json.loads(files[path / "package.json"]).get("name")
        if not name and path / "pyproject.toml" in files:
            meta = tomllib.loads(files[path / "pyproject.toml"])
            name = meta.get("project", {}).get("name") or meta.get("tool", {}).get(
                "poetry", {}
            ).get("name")
    except (ValueError, AttributeError):
        pass

    def unresolved(value):
        return not value or re.search(r"[$@]", str(value)) or SECRET.search(str(value))

    if unresolved(name) and path / "pom.xml" in files:
        try:
            name = (
                xml_root(files[path / "pom.xml"]).findtext("{*}artifactId", "").strip()
            )
        except ValueError:
            pass
    if unresolved(name):
        name = path.name or root.name
    languages = {
        ".py": "Python",
        ".java": "Java",
        ".kt": "Kotlin",
        ".ts": "TypeScript",
        ".tsx": "TypeScript",
        ".js": "JavaScript",
        ".jsx": "JavaScript",
        ".go": "Go",
        ".cs": "C#",
        ".php": "PHP",
        ".rs": "Rust",
        ".rb": "Ruby",
    }
    langs = sorted({languages[p.suffix] for p in files if p.suffix in languages})
    frameworks = {
        "Spring Security": r"spring-boot-starter-security|org\.springframework\.security",
        "Prometheus": "micrometer-registry-prometheus|prometheus-client",
        "QueryDSL": r"com\.querydsl",
        "Spring Boot": "spring-boot|SpringBootApplication",
        "FastAPI": "fastapi",
        "Django": "django",
        "Flask": "flask",
        "NestJS": "@nestjs",
        "Prisma": "prisma",
        "SQLAlchemy": "sqlalchemy",
        "TypeORM": "typeorm",
        "Sequelize": "sequelize",
    }
    stack = [
        k
        for k, v in frameworks.items()
        if any(
            re.search(v, t, re.IGNORECASE)
            if p.name in MARKERS
            else p.suffix in languages
            and re.search(
                r"(?m)^(?:from|import|const|require) .*(?:" + v + ")", t, re.IGNORECASE
            )
            for p, t in files.items()
        )
    ]
    if any(
        (p.name == "package.json" and re.search(r'"express"\s*:', t))
        or (
            p.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
            and re.search(r"""(?:require\s*\(\s*|from\s+)['"]express['"]""", t)
        )
        for p, t in files.items()
    ):
        stack.append("Express")
    stack.extend(enterprise_stack(files))
    stack.extend(label for name, label in DEPLOYMENTS.items() if path / name in files)
    tech = {
        "language": ", ".join(langs),
        "framework": ", ".join(stack),
        "versions": stack_versions(files),
    }
    return slug(name), clean(name), {k: v for k, v in tech.items() if v}
