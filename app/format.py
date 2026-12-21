"""Public format version, independent of data revisions and DB namespaces."""

import json
import re
from pathlib import PurePosixPath

VERSION = 1
LEGACY_VERSION = 1
SUPPORTED_VERSIONS = (1,)
OUTPUT = "docviewer-output"
MARKDOWN_HEADER = f"<!-- schema_version: {VERSION} -->"
PUML_HEADER = f"' schema_version: {VERSION}"


def versioned(model):
    return {"schema_version": LEGACY_VERSION, **model}


def require_version(version, path):
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise ValueError(
            f"{path} — неподдерживаемая версия формата. Поддерживается schema_version: {VERSION}"
        )
    return version


def manifest():
    return (
        json.dumps({"format": "docviewer", "schema_version": VERSION}, indent=2) + "\n"
    )


def _unique_map(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Повтор поля манифеста")
    return data


def check_manifest(content, path):
    try:
        metadata = json.loads(content, object_pairs_hook=_unique_map)
    except ValueError as exc:
        raise ValueError(f"{path} — неверный JSON манифеста") from exc
    if not isinstance(metadata, dict) or metadata.get("format") != "docviewer":
        raise ValueError(f"{path} — требуется манифест DocViewer")
    require_version(metadata.get("schema_version"), path)


def check_header(text, path):
    for line in text.splitlines():
        if m := re.match(
            r"^\s*(?:'|<!--)\s*schema_version\s*:\s*(.*?)\s*(?:-->)?\s*$", line
        ):
            require_version(
                next((v for v in SUPPORTED_VERSIONS if m[1] == str(v)), None), path
            )


def tag_files(files):
    tagged = {}
    for path, text in files.items():
        ext = PurePosixPath(path).suffix.lower()
        if ext in (".yaml", ".yml"):
            if not re.search(r"(?m)^schema_version\s*:", text):
                text = f"schema_version: {VERSION}\n" + text
        elif ext in (".puml", ".md"):
            header = PUML_HEADER if ext == ".puml" else MARKDOWN_HEADER
            if not text.startswith(header):
                text = header + "\n" + text
        tagged[path] = text
    return tagged
