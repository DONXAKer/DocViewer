from pathlib import PurePosixPath

import yaml
from pydantic import ValidationError

from ..format import LEGACY_VERSION, check_header, require_version
from . import v1, v2

IMPORTERS = {1: v1, 2: v2}


class UniqueKeys:
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError(f"Строка {node.start_mark.line + 1} — повтор YAML-ключа")
        return result


class Loader(UniqueKeys, yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError(
                f"Строка {self.peek_event().start_mark.line + 1} — YAML aliases запрещены"
            )
        return super().compose_node(parent, index)


class LocalLoader(UniqueKeys, getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
    """Fast path for generated documents without YAML anchors."""


def read_service(text, path, *, local=False):
    try:
        # LibYAML bypasses compose_node, so always use the strict loader for
        # uploads and any document that could define an anchor.
        loader = LocalLoader(text) if local and "&" not in text else Loader(text)
        root = loader.get_single_node()
        obj = loader.construct_document(root) if root else None
        version = require_version(
            obj.get("schema_version", LEGACY_VERSION)
            if isinstance(obj, dict)
            else LEGACY_VERSION,
            path,
        )
        return IMPORTERS[version].Service.model_validate(obj)
    except ValidationError as exc:
        err = exc.errors()[0]
        cursor = root
        for key in err["loc"]:
            if isinstance(cursor, yaml.MappingNode):
                cursor = next((v for k, v in cursor.value if k.value == key), cursor)
            elif isinstance(cursor, yaml.SequenceNode) and isinstance(key, int):
                cursor = cursor.value[key]
        line = cursor.start_mark.line + 1 if cursor else 1
        raise ValueError(
            f"{path}:{line} — {'.'.join(map(str, err['loc']))} {err['msg']}"
        ) from exc
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ValueError(f"{path} — {exc}") from exc


def merge(previous, files, target=""):
    return validated_bundle(previous, files, target)[0]


def validated_bundle(previous, files, target="", *, local=False):
    versions = set()
    services = {}
    for path, text in files.items():
        if path.suffix.lower() in (".yaml", ".yml"):
            services[path] = read_service(text, str(path), local=local)
            versions.add(services[path].schema_version)
        else:
            check_header(text, path)
    if not services and target in previous:
        service = read_service(
            previous[target]["service.yaml"], target + "/service.yaml"
        )
        services[PurePosixPath("service.yaml")] = service
        versions.add(service.schema_version)
    version = max(versions, default=LEGACY_VERSION)
    docs = IMPORTERS[version].merge(previous, files, target, services)
    return docs, {s.id: s for s in services.values()}
