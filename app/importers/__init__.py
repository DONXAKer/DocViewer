from pathlib import PurePosixPath

import yaml
from pydantic import ValidationError

from ..format import LEGACY_VERSION, check_header, require_version
from . import v1

IMPORTERS = {1: v1}


class Loader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError(
                f"Строка {self.peek_event().start_mark.line + 1} — YAML aliases запрещены"
            )
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError(f"Строка {node.start_mark.line + 1} — повтор YAML-ключа")
        return result


def read_service(text, path):
    try:
        loader = Loader(text)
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
    versions = set()
    services = {}
    for path, text in files.items():
        if path.suffix.lower() in (".yaml", ".yml"):
            services[path] = read_service(text, str(path))
            versions.add(services[path].schema_version)
        else:
            check_header(text, path)
    if len(versions) > 1:
        raise ValueError("Разные версии формата в одном импорте")
    if not services and target in previous:
        service = read_service(
            previous[target]["service.yaml"], target + "/service.yaml"
        )
        services[PurePosixPath("service.yaml")] = service
        versions.add(service.schema_version)
    version = next(iter(versions), LEGACY_VERSION)
    return IMPORTERS[version].merge(previous, files, target, services)
