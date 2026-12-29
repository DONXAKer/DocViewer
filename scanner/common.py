"""Shared input boundaries and normalized identifiers."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml


def digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def slug(value):
    name = re.sub("[^a-zA-Z0-9_.-]+", "-", str(value)).strip("-.").lower()
    if not name or len(name) > 90:
        name = (name[:78] or "item") + "-" + digest(value)[:10]
    return name


SECRET = re.compile(
    r"(?i)password|passwd|secret|token|api[_-]?key|credential|authorization|private[_-]?key|bearer\s|sk-[\w-]{10,}|gh[pousr]_|AKIA[A-Z0-9]{16}|eyJ[\w-]+\."
)


def clean(s):
    s = re.sub(r'(?i)\b[\w+.-]+://[^\s"\x27]+', "[url]", str(s))
    return (
        "[redacted]" if SECRET.search(s) else re.sub(r"[\x00-\x1f\x7f]", " ", s)[:350]
    )


def sqlserver_database(options):
    """Read only databaseName. A braced JDBC value may contain ; and escaped }}."""
    pos = 0
    database = ""
    while pos < len(options):
        if options[pos] in "; \t\r\n":
            pos += 1
            continue
        key = re.compile(r"([^;={}]+)=").match(options, pos)
        if not key:
            raise ValueError("Invalid JDBC property")
        pos = key.end()
        while pos < len(options) and options[pos].isspace():
            pos += 1
        if options.startswith("{", pos):
            start = pos + 1
            pos = start
            while True:
                pos = options.find("}", pos)
                if pos < 0:
                    raise ValueError("Unclosed JDBC property")
                if not options.startswith("}}", pos):
                    break
                pos += 2
            value = options[start:pos]
            pos += 1
            while pos < len(options) and options[pos].isspace():
                pos += 1
            if pos < len(options) and options[pos] != ";":
                raise ValueError("Invalid JDBC property delimiter")
        else:
            end = options.find(";", pos)
            end = len(options) if end < 0 else end
            value = options[pos:end].strip()
            pos = end
        if key[1].strip().lower() == "databasename" and re.fullmatch(r"[\w.-]+", value):
            database = value
    return database


def address(value):
    """Discard credentials, query and fragment before persisting a connection."""
    try:
        value = value.strip().removeprefix("jdbc:")
        if re.match(r"(?i)^sqlserver://", value) and ";" in value:
            server, _, options = value.partition(";")
            value = server + "/" + sqlserver_database(options)
        url = urlsplit(value)
        if url.scheme in ("oracle", "oracleoci") and not url.hostname:
            # Thin drivers allow credentials before @ and either /service or :SID.
            match = re.fullmatch(
                r"(?:/{2})?([\w.-]+(?::\d+)?)(?:[/:]([\w.-]+))?",
                url.path.rpartition("@")[2],
            )
            if match and "@" in url.path:
                return url.scheme, match[1], "/" + (match[2] or "")
            return "", "", ""
        host = url.hostname or ""
        if url.port:
            host += ":" + str(url.port)
        return url.scheme, host, url.path
    except ValueError:
        return "", "", ""


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def yml(obj):
    return yaml.dump(
        obj,
        Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper),
        allow_unicode=True,
        sort_keys=False,
    )


def save(path: Path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", dir=path.parent, encoding="utf8", delete=False
    ) as f:
        f.write(text)
    os.replace(f.name, path)


def load(path):
    if not path.is_file():
        return {}
    return (
        yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if path.suffix == ".yaml"
        else json.loads(path.read_text(encoding="utf-8"))
    )


def fact(kind, source, **values):
    return dict(kind=kind, source=source, **values)
