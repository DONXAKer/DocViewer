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


def address(value):
    """Discard credentials, query and fragment before persisting a connection."""
    try:
        url = urlsplit(value.removeprefix("jdbc:"))
        host = url.hostname or ""
        if url.port:
            host += ":" + str(url.port)
        return url.scheme, host, url.path
    except ValueError:
        return "", "", ""


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def yml(obj):
    return yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)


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
