"""Generate standalone sample exports without starting a server."""

import json
from pathlib import Path

from app.export import markdown, offline
from app.main import demo

model = demo()
out = Path("dist")
out.mkdir(exist_ok=True)
(out / "DocViewer.html").write_text(offline(model), encoding="utf-8")
(out / "Markdown.zip").write_bytes(markdown(model))
(out / "architecture.json").write_text(
    json.dumps(model, ensure_ascii=False, indent=2), encoding="utf-8"
)
