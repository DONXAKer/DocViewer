from typing import Literal

from ..internals import Internals
from . import v1


class Service(v1.Service):
    schema_version: Literal[2] = 2
    internals: Internals | None = None


def merge(previous, files, target, services):
    return v1.merge(previous, files, target, services)
