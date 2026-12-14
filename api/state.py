"""Vercel Python serverless handler for /api/state."""

import json
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _read_json_safe(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _read_jsonl_safe(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def build_state() -> dict[str, Any]:
    return {
        "smoke": _read_json_safe(ROOT / "smoke_archil_result.json"),
        "archil_bench": _read_json_safe(ROOT / "lineage_archil_bench.json"),
        "train_questions": _read_jsonl_safe(ROOT / "eval" / "train.jsonl"),
        "holdout_questions": _read_jsonl_safe(ROOT / "eval" / "holdout.jsonl"),
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps(build_state(), default=str).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
