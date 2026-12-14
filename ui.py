"""Local Mission-Control UI server for Lineage (zero external dependencies)."""

import json
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import duckdb

from eval.checker import check_sql
from mutations import MUTATIONS
from runner import DEFAULT_DB, DEFAULT_GENOME, ROOT, answer_question

STATIC_DIR = ROOT / "static"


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


def _get_state() -> dict[str, Any]:
    genome_files = {}
    for p in sorted(DEFAULT_GENOME.rglob("*")):
        if p.is_file() and p.name != "log.jsonl":
            rel = "genome/" + p.relative_to(DEFAULT_GENOME).as_posix()
            genome_files[rel] = p.read_text(encoding="utf-8", errors="replace")

    local_cache = {}
    cache_dir = ROOT / ".archil_local" / "cache"
    if cache_dir.exists():
        for p in sorted(cache_dir.glob("*.jsonl")):
            rows = _read_jsonl_safe(p)
            local_cache[p.stem] = {
                "count": len(rows),
                "passed": sum(1 for r in rows if r.get("passed")),
                "rows": rows,
            }

    return {
        "smoke": _read_json_safe(ROOT / "smoke_archil_result.json"),
        "archil_bench": _read_json_safe(ROOT / "lineage_archil_bench.json"),
        "local_cache": local_cache,
        "mutations": [
            {
                "id": m["id"],
                "kind": m["kind"],
                "file": m["file"],
                "mode": m.get("mode", "replace"),
                "rationale": m["rationale"],
                "content": m["content"],
            }
            for m in MUTATIONS
        ],
        "genome": genome_files,
        "train_questions": _read_jsonl_safe(ROOT / "eval" / "train.jsonl"),
        "holdout_questions": _read_jsonl_safe(ROOT / "eval" / "holdout.jsonl"),
    }


def _execute_preview(sql: str) -> dict[str, Any]:
    if not sql.strip():
        return {"columns": [], "rows": []}
    try:
        con = duckdb.connect(str(DEFAULT_DB), read_only=True)
        rel = con.execute(sql)
        cols = [d[0] for d in rel.description] if rel.description else []
        rows = [[str(v) if not isinstance(v, (int, float, str, type(None))) else v for v in r] for r in rel.fetchmany(25)]
        con.close()
        return {"columns": cols, "rows": rows}
    except Exception as exc:
        return {"error": str(exc)}


class LineageHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        elif parsed.path == "/api/state":
            self._send_json(_get_state())
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}

        if parsed.path == "/api/ask":
            question = str(payload.get("question", "")).strip()
            qid = str(payload.get("id", "")).strip()
            split = str(payload.get("split", "train")).strip()
            if not question:
                self._send_json({"error": "question is required"}, status=400)
                return
            try:
                res = answer_question(question, genome_dir=DEFAULT_GENOME, db_path=DEFAULT_DB)
                preview = _execute_preview(res.get("sql", ""))
                chk = check_sql(qid, res.get("sql", ""), split=split, db_path=DEFAULT_DB) if qid else None
                self._send_json({"result": res, "preview": preview, "check": chk})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
        elif parsed.path == "/api/run-smoke":
            proc = subprocess.run(
                [sys.executable, "smoke_archil.py"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=120,
            )
            self._send_json({
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "smoke": _read_json_safe(ROOT / "smoke_archil_result.json"),
            })
        elif parsed.path == "/api/run-tests":
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_checker.py", "-v"],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=60,
            )
            self._send_json({
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            })
        else:
            self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    port = 8000
    server = ThreadingHTTPServer(("127.0.0.1", port), LineageHandler)
    print(f"Lineage UI running at http://127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
