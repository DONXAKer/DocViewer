"""Static Java EE / Jakarta EE descriptors, resources and Faces views."""

import re
import xml.etree.ElementTree as ET

from .common import digest, fact

VIEWS = {".xhtml", ".jsp", ".jspx"}
DESCRIPTORS = {"web.xml", "faces-config.xml", "persistence.xml", "ejb-jar.xml"}


def xml_root(text):
    if "<!ENTITY" in text:
        raise ValueError("XML entities")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("XML") from exc


def persistence_urls(path, text):
    for index, unit in enumerate(xml_root(text).iterfind(".//{*}persistence-unit")):
        uid = digest([path.as_posix(), index, unit.get("name")])
        for i, prop in enumerate(unit.iterfind(".//{*}property")):
            if prop.get("name") in {
                "javax.persistence.jdbc.url",
                "jakarta.persistence.jdbc.url",
                "hibernate.connection.url",
            }:
                yield f"jdbc.url.{uid}.{i}", prop.get("value", "")


def descriptor_facts(path, text):
    root = xml_root(text)
    for mapping in root.iterfind(".//{*}servlet-mapping"):
        servlet = mapping.findtext("{*}servlet-name", "").strip()
        for pattern in mapping.findall("{*}url-pattern"):
            if servlet and pattern.text:
                yield fact(
                    "servlet_mapping",
                    str(path),
                    name=servlet,
                    value=pattern.text.strip(),
                )
    for bean in root.iterfind(".//{*}managed-bean"):
        name = bean.findtext("{*}managed-bean-name", "").strip()
        cls = bean.findtext("{*}managed-bean-class", "").strip()
        if name and cls:
            yield fact("bean", str(path), value=name + " → " + cls)
    for node in root.iterfind(".//{*}ejb-name"):
        if node.text:
            yield fact("ejb", str(path), value=node.text.strip())
    for unit in root.iterfind(".//{*}persistence-unit"):
        name = unit.get("name", "")
        for tag in ("jta-data-source", "non-jta-data-source"):
            datasource = unit.findtext("{*}" + tag, "").strip()
            if re.fullmatch(r"[\w./:-]+", datasource):
                name += " → " + datasource
        if name:
            yield fact("persistence", str(path), value=name)


def view_facts(path, text):
    text = re.sub(r"(?s)<!--.*?-->|<%--.*?--%>", "", text)
    if not re.search(
        r"(?:jsf/|jakarta\.faces\.|primefaces\.org/|<(?:h|f|ui|p):)", text
    ):
        return
    view = path.as_posix().split("webapp/")[-1]
    actions = sorted(
        set(
            re.findall(
                r"""\b(?:action|actionListener|listener)\s*=\s*['"]#\{\s*(\w+(?:\.\w+)+)\s*(?=[(}])""",
                text,
            )
        )
    )
    for action in actions or [""]:
        yield fact("view", str(path), value=view + (" → " + action if action else ""))


def mask_literals(text):
    # Braces in quoted path parameters must not split an annotation block.
    return re.sub(
        r""" "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])' """,
        lambda m: " " * len(m[0]),
        text,
        flags=re.VERBOSE,
    )


def declaration_mask(text):
    # Array initializers inside annotation arguments are not method bodies.
    masked = mask_literals(text)
    depth = 0
    chars = list(masked)
    for token in re.finditer(r"[(){};]", masked):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            depth = max(0, depth - 1)
        elif depth:
            chars[token.start()] = " "
    return "".join(chars)


def class_scopes(text):
    """Separate sibling and nested types while preserving source line numbers."""
    masked = declaration_mask(text)
    stack = []
    children = []
    boundary = 0
    pending = None
    for token in re.finditer(
        r"\b(?:class|interface|record|object)\s+\w+|[{};]", masked
    ):
        if token[0] == "{":
            stack.append(pending)
        elif token[0] == "}":
            if stack and (start := stack.pop()) is not None:
                # A nested class has already been emitted. Blank it in its parent.
                parts = []
                cursor = token.end()
                while children and children[-1][0] > start:
                    left, right = children.pop()
                    parts.extend(
                        (text[right:cursor], re.sub(r"[^\n]", " ", text[left:right]))
                    )
                    cursor = left
                parts.append(text[start:cursor])
                yield start, "".join(reversed(parts))
                children.append((start, token.end()))
        elif token[0] != ";":
            pending = boundary
            continue
        pending = None
        boundary = token.end()
    if not children:
        yield 0, text


def annotation_args(header, annotation):
    """Split only at top-level commas, preserving arrays and nested annotations."""
    masked = mask_literals(header)
    opening = re.compile(r"\s*\(").match(masked, annotation.end())
    if not opening:
        return {}
    args = {}
    start = opening.end()
    depth = 0
    for token in re.compile(r"[(){},]").finditer(masked, start):
        if token[0] in "({":
            depth += 1
        elif not depth:
            arg = header[start : token.start()].strip()
            named = re.match(r"(\w+)\s*=\s*", arg)
            if named:
                args[named[1]] = arg[named.end() :]
            else:
                args["value"] = arg
            if token[0] == ")":
                return args
            start = token.end()
        elif token[0] in ")}":
            depth -= 1
    return {}


def string_arg(args, key, default):
    match = re.fullmatch(r'"([^"]+)"', args.get(key, ""))
    return match[1] if match else default


def resolve_servlets(rows):
    """Apply descriptor mappings without changing per-file cache entries."""
    mappings = {}
    for row in rows:
        if row["kind"] == "servlet_mapping":
            mappings.setdefault(row["name"], []).append(row)
    result = []
    for row in rows:
        if row["kind"] == "servlet_mapping":
            result.append(
                fact("servlet", row["source"], value=row["name"] + " → " + row["value"])
            )
        elif row["kind"] == "servlet_method":
            for mapping in mappings.get(row["name"], []):
                result.append(
                    fact(
                        "endpoint",
                        row["source"],
                        value=row["value"] + " " + mapping["value"],
                    )
                )
        elif row.get("servlet") not in mappings:
            result.append(row)
    return result


def declaration_span(masked, pos):
    start = max(masked.rfind(c, 0, pos) for c in "{};") + 1
    end = re.compile(r"[{};]").search(masked, pos)
    return slice(start, end.start() if end else None)


def java_facts(text, src, package, ejb_import):
    application = re.search(r'@ApplicationPath\s*\(\s*(?:value\s*=\s*)?"([^"]*)"', text)
    if application:
        yield fact("rest_base", src(application.start()), value=application[1])
    path_pattern = r'@Path\s*\(\s*(?:value\s*=\s*)?"([^"]*)"'
    cls = re.search(r"\b(?:class|interface|record)\s+(\w+)", text)
    if not cls:
        return
    header = text[: cls.start()]
    bean = re.search(r"@(ManagedBean|Named)\b", header)
    if bean:
        args = annotation_args(header, bean)
        name = string_arg(
            args,
            "name" if bean[1] == "ManagedBean" else "value",
            cls[1][:1].lower() + cls[1][1:],
        )
        yield fact("bean", src(bean.start()), value=name + " → " + cls[1])
    ejb = re.search(r"@(Stateless|Stateful|MessageDriven|Singleton)\b", header)
    if ejb and (ejb[1] != "Singleton" or ejb_import):
        yield fact("ejb", src(ejb.start()), value=ejb[1] + " " + cls[1])
    servlet = re.search(r"@WebServlet\b", header)
    if servlet:
        args = annotation_args(header, servlet)
        name = string_arg(args, "name", package + "." + cls[1] if package else cls[1])
        patterns = re.findall(
            r'"((?:/|\*\.)[^"]*)"', args.get("urlPatterns", args.get("value", ""))
        )
        methods = sorted(
            set(re.findall(r"\bdo(Get|Post|Put|Delete|Head|Options)\s*\(", text))
        )
        source = src(servlet.start())
        for method in methods:
            yield fact("servlet_method", source, name=name, value=method.upper())
        for pattern in patterns:
            yield fact("servlet", source, value=name + " → " + pattern, servlet=name)
            for method in methods:
                yield fact(
                    "endpoint",
                    source,
                    value=method.upper() + " " + pattern,
                    servlet=name,
                )
    base = re.search(path_pattern, header)
    if not base:
        return
    masked = declaration_mask(text)
    for verb in re.finditer(r"@(GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS)\b", masked):
        declaration = text[declaration_span(masked, verb.start())]
        sub = re.search(path_pattern, declaration)
        route = "/".join(
            filter(None, (base[1].strip("/"), sub[1].strip("/") if sub else ""))
        )
        yield fact(
            "endpoint", src(verb.start()), value=verb[1] + " /" + route, jaxrs=True
        )


def enterprise_stack(files):
    detected = set()
    for path, text in files.items():
        if path.suffix not in VIEWS | {
            ".java",
            ".kt",
        } and path.name not in DESCRIPTORS | {"pom.xml"}:
            continue
        if (
            (path.suffix in VIEWS and re.search(r"<(?:h|f|ui):", text))
            or path.name == "faces-config.xml"
            or re.search(r"(?:\bfaces\.|/jsf/|<artifactId>jsf-api<)", text)
        ):
            detected.add("JSF")
        if "primefaces.org/" in text or "<artifactId>primefaces</artifactId>" in text:
            detected.update(("JSF", "PrimeFaces"))
        if path.name == "persistence.xml":
            detected.add("JPA")
        if path.name == "ejb-jar.xml":
            detected.add("EJB")
        for namespace, package in re.findall(
            r"\b(javax|jakarta)\.(faces|ejb|ws\.rs|servlet|enterprise|persistence|jms)\.",
            text,
        ):
            detected.add(
                {
                    "faces": "JSF",
                    "ejb": "EJB",
                    "ws.rs": "JAX-RS",
                    "servlet": "Servlet",
                    "enterprise": "CDI",
                    "persistence": "JPA",
                    "jms": "JMS",
                }[package]
            )
            if package in {"faces", "ejb", "ws.rs", "enterprise"}:
                detected.add("Java EE" if namespace == "javax" else "Jakarta EE")
        if (
            "<artifactId>javaee-api</artifactId>" in text
            or "xmlns.jcp.org/xml/ns/javaee" in text
        ):
            detected.add("Java EE")
        if "jakarta.jakartaee" in text or "jakarta.ee/xml/ns/jakartaee" in text:
            detected.add("Jakarta EE")
    return sorted(detected)
