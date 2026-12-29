"""Static technology adapters emit only normalized, source-backed facts."""

import re
from dataclasses import dataclass

from .common import fact
from .enterprise import xml_root
from .source_text import masked_source

DEPLOYMENTS = {
    "wrangler.toml": "Cloudflare Workers",
    "netlify.toml": "Netlify Functions",
}


@dataclass(frozen=True)
class Client:
    namespace: str
    receiver: str
    operations: str
    resource: str
    protocol: str

    def detect(self, text, source):
        if self.namespace not in text:
            return
        names = set(re.findall(r"\b(?:" + self.receiver + r")\s+(\w+)\b", text))
        for match in re.finditer(
            r"\b(\w+)\s*\.\s*(" + self.operations + r")\s*\(", text
        ):
            if match[1] in names:
                yield fact(
                    "integration",
                    source(match.start()),
                    resource=self.resource,
                    protocol=self.protocol,
                    value=match[2],
                )


CLIENTS = (
    Client(
        "software.amazon.awssdk.services.s3",
        "S3(?:Async)?Client",
        "getObject|putObject|deleteObjects?|listObjectsV2|headObject|copyObject",
        "s3",
        "S3",
    ),
    Client(
        "org.springframework.mail", "JavaMailSender|MailSender", "send", "mail", "SMTP"
    ),
    Client(
        "com.google.api.services.sheets",
        "Sheets",
        "spreadsheets",
        "google-sheets",
        "Google Sheets API",
    ),
)


def repository_access(text, source):
    repository_types = {
        alias: model
        for model, alias in re.findall(
            r"\b([A-Z]\w*)Repository\s+(\w+)Repository\b", text
        )
    }
    for m in re.finditer(
        r"\b(\w+)Repository\.(find\w*|get\w*|save\w*|delete\w*|count|exists\w*)\(", text
    ):
        yield fact(
            "model_access",
            source(m.start()),
            name=repository_types.get(m[1], m[1]),
            op="write" if m[2].startswith(("save", "delete")) else "read",
        )


def jvm(path, raw, source):
    text = masked_source(raw)
    if re.search(r"\bimport\s+com\.pengrad\.telegrambot\.", text):
        for listener in re.finditer(r"\.setUpdatesListener\s*\(", text):
            yield fact(
                "telegram",
                source(listener.start()),
                resource="telegram",
                protocol="Telegram Bot API",
                direction="in",
                value="Получение обновлений Telegram",
            )
        for sender in re.finditer(r"\bSendMessage\s*\(", text):
            if re.search(r"\.execute\s*\(", text):
                yield fact(
                    "telegram",
                    source(sender.start()),
                    resource="telegram",
                    protocol="Telegram Bot API",
                    direction="out",
                    value="Отправка сообщений Telegram",
                )

    for client in CLIENTS:
        yield from client.detect(text, source)
    if "okhttp3" in text:
        for m in re.finditer(
            r'\bRequest\.Builder\s*\(\s*\)\s*\.url\s*\(\s*"(https?://[^"]+)"', raw
        ):
            if text[m.start()].isspace():
                continue
            yield fact("call", source(m.start()), target=m[1], method="HTTP")
    if re.search(r"\b(?:javax|jakarta)\.xml\.ws\.", text):
        for m in re.finditer(
            r'\b(?:BindingProvider\.)?ENDPOINT_ADDRESS_PROPERTY\s*,\s*"(https?://[^"]+)"',
            raw,
        ):
            if text[m.start()].isspace():
                continue
            yield fact(
                "call", source(m.start()), target=m[1], method="SOAP", protocol="SOAP"
            )
    if "com.querydsl." in text:
        models = {
            alias: model
            for model, alias in re.findall(r"\bQ([A-Z]\w*)\s+(\w+)\s*=", text)
        }
        for m in re.finditer(
            r"\.(from|selectFrom|(?:left|right|inner)?[Jj]oin|update|delete|insert)\s*\(\s*(\w+)\s*[,)]",
            text,
        ):
            if m[2] in models:
                yield fact(
                    "model_access",
                    source(m.start()),
                    name=models[m[2]],
                    op="write" if m[1] in {"update", "insert", "delete"} else "read",
                )


def functions(path, text, source):
    if path.parent.parts[-2:] != ("netlify", "functions"):
        return
    if m := re.search(
        r"\b(?:exports\.handler|export\s+(?:const|async function)\s+handler)\b",
        masked_source(text),
    ):
        yield fact(
            "endpoint",
            source(m.start()),
            value="HTTP /.netlify/functions/" + path.stem,
        )


ADAPTERS = (
    (frozenset({".java", ".kt"}), jvm),
    (frozenset({".js", ".ts", ".mjs", ".cjs"}), functions),
)


def integrations(path, text, source):
    for extensions, adapter in ADAPTERS:
        if path.suffix in extensions:
            yield from adapter(path, text, source)


def wsdl(path, text):
    document = xml_root(text)
    for port in document.findall("{*}portType"):
        for operation in port.findall("{*}operation"):
            name = operation.get("name", "")
            if re.fullmatch(r"[\w.-]+", name):
                yield fact("contract", f"{path}:1", value="SOAP " + name)


DOCUMENT_ADAPTERS = {".wsdl": wsdl}


def worker(group):
    for path, text in group.items():
        if path.suffix not in {".ts", ".js", ".mjs"}:
            continue
        code = masked_source(text)
        handler = re.search(r"export\s+default\s*\{\s*(?:async\s+)?fetch\s*\(", code)
        if not handler:
            handler = next(
                (
                    m
                    for m in re.finditer(
                        r"""\baddEventListener\s*\(\s*["']fetch["']""", text
                    )
                    if not code[m.start()].isspace()
                ),
                None,
            )
        if handler:
            line = text.count("\n", 0, handler.start()) + 1
            yield fact("endpoint", f"{path}:{line}", value="HTTP /*")


PROJECT_ADAPTERS = {"wrangler.toml": worker}


def project_facts(root, group):
    for marker, adapter in PROJECT_ADAPTERS.items():
        if root / marker in group:
            yield from adapter(group)
