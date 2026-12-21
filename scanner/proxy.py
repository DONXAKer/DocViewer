"""Static same-origin routes. Only consult files already selected by discovery."""

import re
from pathlib import PurePosixPath

from .common import SECRET


def proxy_routes(group, *, rewrites=None):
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

    defaults = {}
    for path, text in group.items():
        if path.name == "entrypoint.sh":
            for match in re.finditer(
                r'(?m)^\s*(?:export\s+)?(\w+)="\$\{\1:-https?://([\w.:-]+)\}"', text
            ):
                defaults[match[1]] = match[2]
    routes = []
    for path, text in configs.items():
        text = re.sub(r"\$\{(\w+)\}", lambda m: defaults.get(m[1], "$" + m[1]), text)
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
                variables.update(
                    re.findall(r"\bset\s+\$(\w+)\s+(?:https?://)?([\w.:-]+);", block)
                )
            target = None
            for source, block in directives:
                upstream = re.search(
                    r"\bproxy_pass\s+(?:https?://|(?=\$))([^/;\s]+)(?:/[^;\s]*)?;",
                    block,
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
            if rewrites is not None and target and mode in (None, "^~"):
                rewrite = re.search(
                    r"\brewrite\s+\^(/[\w/-]+)/\(\.\*\)\s+/\$1\s+break;", body
                )
                if rewrite and pattern.startswith(rewrite[1] + "/"):
                    rewrites.append((rewrite[1], pattern, target))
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
    exact, regex, prefixes = set(), set(), {}
    for mode, pattern, target in routes:
        if mode in ("=", "~"):
            if pattern == path:
                (exact if mode == "=" else regex).add(target)
        elif path.startswith(pattern):
            prefixes.setdefault(len(pattern), set()).add((mode, target))

    longest = prefixes[max(prefixes)] if prefixes else set()
    # Only the selected prefix can suppress regex matching. Conflicting
    # configurations for the same path must not invent a unique upstream.
    if exact:
        targets = exact
    elif regex:
        targets = {target for mode, target in longest if mode == "^~"}
        if not longest or any(mode != "^~" for mode, _ in longest):
            targets.update(regex)
    else:
        targets = {target for _, target in longest}
    if len(targets) == 1:
        return next(iter(targets))


def proxy_rewrite_target(rewrites, routes, route):
    """Only invert literal prefix removal in the selected nginx location."""
    targets = {
        target
        for prefix, pattern, target in rewrites
        if (prefix + route).startswith(pattern)
        and proxy_target(routes, prefix + route) == target
    }
    return next(iter(targets)) if len(targets) == 1 else None
