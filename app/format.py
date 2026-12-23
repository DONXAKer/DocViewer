"""Public format version, independent of data revisions and DB namespaces."""

import json
import re
from pathlib import PurePosixPath

import yaml

VERSION = 2
LEGACY_VERSION = 1
SUPPORTED_VERSIONS = (1, 2)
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


def manifest(version=VERSION):
    require_version(version, "manifest.json")
    return (
        json.dumps({"format": "docviewer", "schema_version": version}, indent=2) + "\n"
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


def tag_files(files, schema_version=None):
    if schema_version is not None:
        require_version(schema_version, "service.yaml")

    def content_version(path, text):
        if PurePosixPath(path).suffix.lower() not in (".yaml", ".yml"):
            return LEGACY_VERSION
        explicit = re.search(r"(?m)^schema_version\s*:\s*(\d+)\s*$", text)
        if explicit:
            return int(explicit[1])
        return 2 if re.search(r"(?m)^internals\s*:", text) else LEGACY_VERSION

    bundle_version = schema_version or max(
        (content_version(path, text) for path, text in files.items()),
        default=LEGACY_VERSION,
    )
    tagged = {}
    for path, text in files.items():
        ext = PurePosixPath(path).suffix.lower()
        version = schema_version or content_version(path, text)
        if ext in (".yaml", ".yml"):
            if schema_version == LEGACY_VERSION and re.search(
                r"(?m)^internals\s*:", text
            ):
                data = yaml.safe_load(text) or {}
                data.pop("internals", None)
                data["schema_version"] = LEGACY_VERSION
                text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
            elif re.search(r"(?m)^schema_version\s*:", text):
                text = re.sub(
                    r"(?m)^schema_version\s*:.*$",
                    f"schema_version: {version}",
                    text,
                    count=1,
                )
            else:
                text = f"schema_version: {version}\n" + text
        elif ext in (".puml", ".md"):
            header = PUML_HEADER if ext == ".puml" else MARKDOWN_HEADER
            expected = (
                f"' schema_version: {bundle_version}"
                if ext == ".puml"
                else f"<!-- schema_version: {bundle_version} -->"
            )
            if not text.startswith(expected):
                text = expected + "\n" + re.sub(
                    r"^(?:' schema_version: \d+|<!-- schema_version: \d+ -->)\n",
                    "",
                    text,
                )
        tagged[path] = text
    return tagged
