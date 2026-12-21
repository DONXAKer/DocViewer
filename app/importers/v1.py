"""DocViewer format v1. Missing versions denote the original pre-version files."""

from pathlib import PurePosixPath as Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..analysis_data import Report
from ..plant import parse
from ..schema_choices import Decision

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")]
Access = list[Literal["read", "write"]]


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Table(Spec):
    name: str = Field(min_length=1)
    access: Access = Field(min_length=1)


class Database(Spec):
    id: Id
    engine: str = ""
    namespace: Id = Field("public", alias="schema")
    diagram: str = ""
    owner: bool = False
    tables: list[Table] = []
    access: Access = []


class Cache(Spec):
    id: Id
    key: str = ""
    ttl: int | None = Field(None, ge=0)
    access: Access = Field(min_length=1)


class Dependency(Spec):
    service: Id | None = None
    external: Id | None = None
    protocol: str = "REST"
    direction: Literal["in", "out"] = "out"
    description: str = ""
    endpoint: str = ""

    @model_validator(mode="after")
    def target(self):
        if self.direction == "in" and not self.external:
            raise ValueError("Входящее событие требует external")
        if bool(self.service) == bool(self.external):
            raise ValueError("Укажите service или external")
        return self


class Message(Spec):
    broker: Id
    topic: Id | None = None
    queue: Id | None = None
    event: str = ""

    @model_validator(mode="after")
    def channel(self):
        if bool(self.topic) == bool(self.queue):
            raise ValueError("Укажите topic или queue")
        return self


class Messaging(Spec):
    publish: list[Message] = []
    consume: list[Message] = []


class Schedule(Spec):
    name: str = Field(min_length=1)
    schedule: str = Field(min_length=1)
    zone: str = ""
    source: str = ""


class ObjectMerge(Spec):
    duplicate: str = Field(min_length=1)
    primary: str = Field(min_length=1)


class Service(Spec):
    schema_version: Literal[1] = 1
    id: Id
    name: str = ""
    owner: str = ""
    description: str = ""
    domain: str = ""
    repository: str = ""
    technology: dict[str, str | int | float] = {}
    dependencies: list[Dependency] = []
    databases: list[Database] = []
    caches: list[Cache] = []
    messaging: Messaging = Messaging()
    endpoints: list[str] = []
    schedules: list[Schedule] = []
    ai_reports: dict[str, Report] = {}
    schema_decisions: list[Decision] = Field(default_factory=list, max_length=5000)
    object_merges: list[ObjectMerge] = Field(default_factory=list, max_length=500)


def merge(previous, files, target, services):
    """A YAML upload replaces a service. A standalone attachment patches one service."""
    docs = previous.copy()
    manifests = [p for p in files if p.suffix.lower() in (".yaml", ".yml")]
    used, changed = set(), set()
    if not manifests:
        if target not in previous or not files:
            raise ValueError("Добавьте service.yaml или выберите существующий сервис")
        manifests = [Path("service.yaml")]
        files = {**{Path(k): v for k, v in previous[target].items()}, **files}
    folders = set()
    for path in manifests:
        if path.parent in folders:
            raise ValueError(f"{path} — положите каждый сервис в отдельную папку")
        folders.add(path.parent)
        service = services[path]
        if service.id in changed:
            raise ValueError(f"{path} — повтор сервиса {service.id}")
        changed.add(service.id)
        bundle = {"service.yaml": files[path]}
        used.add(path)
        for db in service.databases:
            if db.diagram:
                source = path.parent / db.diagram
                if source not in files or source.suffix.lower() != ".puml":
                    raise ValueError(f"{path} — нет файла {db.diagram}")
                parse(files[source], str(source))
                used.add(source)
                bundle[db.diagram] = files[source]
        for md in files:
            if md.parent == path.parent and md.suffix.lower() == ".md":
                bundle[md.name] = files[md]
                used.add(md)
        docs[service.id] = bundle
    if unused := files.keys() - used:
        raise ValueError("Нет ссылки на файл " + str(next(iter(unused))))
    return docs
