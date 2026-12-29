"""Portable snapshot encodings. Chunk paths never come from project names."""

import base64
import gzip
import json
from hashlib import sha256

COMPRESS_AT = 128 * 1024


def encode(value, threshold=COMPRESS_AT):
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    if len(raw) < threshold:
        return raw.decode().replace("<", r"\u003c")
    compressed = gzip.compress(raw, compresslevel=5, mtime=0)
    return json.dumps({"gzip": base64.b64encode(compressed).decode()})


def split(model):
    nodes, files, chunks, groups, terms = [], {}, {}, {}, {}
    for original in model["nodes"]:
        node = original.copy()
        uid = node["id"]
        group = node.get("db") or uid
        details = {
            key: node.pop(key)
            for key in ("internals", "markdown", "fields", "diagrams")
            if node.get(key)
        }
        if details:
            groups.setdefault(group, {})[uid] = details
            terms[uid] = sorted(
                {
                    op["name"]
                    for op in details.get("internals", {}).get("operations", [])
                }
                | {column["name"] for column in details.get("fields", [])}
            )
        nodes.append(node)
    for group, payload in groups.items():
        data = encode(payload, 0)
        key = sha256(data.encode()).hexdigest()
        files[f"data/{key}.js"] = f"document.currentScript.payload={data};"
        chunks[group] = key
    return {**model, "nodes": nodes, "chunks": chunks, "terms": terms}, files
