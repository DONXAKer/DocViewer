"""Static same-origin routes. Only consult files already selected by discovery."""

import re
from pathlib import PurePosixPath

from .common import SECRET


def proxy_routes(group):
    configs = {
        p: re.sub(r"(?m)#[^\n]*", "", text)
        for p, text in group.items()
        if p.suffix == ".conf"
    }
    if not configs:
        return []
    # Dockerfiles can rename snippets, e.g. nginx.api.conf -> /etc/nginx/api.conf.
    copied = {}
    for path, text in group.items():
        if path.name != "Dockerfile":
            continue
        for match in re.finditer(r"(?im)^\s*COPY[ \t]+(\S+\.conf)[ \t]+(\S+)", text):
            source = path.parent / match[1]
            if source in configs:
                dest = PurePosixPath(match[2])
                copied[dest / source.name if match[2].endswith("/") else dest] = source

    routes = []
    for path, text in configs.items():
        for location in re.finditer(
            r"""\blocation\s+(?:(=|\^~|~)\s+)?["']?([^\s"'{}]+)["']?\s*\{([^{}]*)\}""",
            text,
        ):
            mode, pattern, body = location.groups()
            directives = [(path, body)]
            for include in re.finditer(r"\binclude\s+([^;\s]+);", body):
                dest = PurePosixPath(include[1])
                target = copied.get(
                    dest,
                    path.parent / dest.name
                    if dest.is_absolute()
                    else path.parent / dest,
                )
                if target in configs:
                    directives.append((target, configs[target]))
            variables = {}
            for _, block in directives:
                variables.update(re.findall(r"\bset\s+\$(\w+)\s+([\w.:-]+);", block))
            target = None
            for source, block in directives:
                upstream = re.search(
                    r"\bproxy_pass\s+https?://([^/;\s]+)(?:/[^;\s]*)?;", block
                )
                if not upstream:
                    continue
                host = upstream[1]
                if host.startswith("$"):
                    host = variables.get(host[1:], "")
                if re.fullmatch(r"[\w.-]+(?::\d{1,5})?", host) and not SECRET.search(
                    host
                ):
                    target = (host.lower(), str(path), str(source))
                break
            # Keep non-proxied locations too: a specific static or 404
            # location takes precedence over a broader proxied prefix.
            if mode == "~":
                # Never evaluate arbitrary regexes from a scanned project.
                match = re.fullmatch(r"\^(/[\w/-]*)\(([\w|-]+)\)([\w/-]*)\$", pattern)
                if match:
                    for choice in match[2].split("|"):
                        routes.append(("~", match[1] + choice + match[3], target))
            elif pattern.startswith("/"):
                routes.append((mode, pattern, target))
    return routes


def proxy_target(routes, path):
    """Choose one unambiguous exact match, literal regex or longest prefix."""
    matches = {}
    for mode, pattern, target in routes:
        if mode in ("=", "~"):
            if pattern != path:
                continue
            priority = (3 if mode == "=" else 1, 0)
        else:
            if not path.startswith(pattern):
                continue
            priority = (2 if mode == "^~" else 0, len(pattern))
        matches.setdefault(priority, set()).add(target)
    if matches:
        targets = matches[max(matches)]
        if len(targets) == 1:
            return next(iter(targets))
