"""Lineage solver harness: loads genome/, runs a 6-step Groq tool loop, and scores via checker.py."""

import argparse
import importlib.util
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any

from eval.checker import check_sql

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "data" / "warehouse.duckdb"
DEFAULT_GENOME = ROOT / "genome"
MAX_STEPS = 6


def load_env(env_path: Path = ROOT / ".env") -> None:
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def load_genome_prompt(genome_dir: Path) -> str:
    parts = []
    prompt_file = genome_dir / "prompt.md"
    if prompt_file.exists():
        parts.append(prompt_file.read_text(encoding="utf-8").strip())

    skills_dir = genome_dir / "skills"
    if skills_dir.exists():
        for p in sorted(skills_dir.glob("*.md")):
            parts.append(p.read_text(encoding="utf-8").strip())

    lessons_file = genome_dir / "memory" / "lessons.md"
    if lessons_file.exists():
        content = lessons_file.read_text(encoding="utf-8").strip()
        if content:
            parts.append(content)

    return "\n\n---\n\n".join(parts)


def load_tools(genome_dir: Path) -> dict[str, Any]:
    tools = {}
    tools_dir = genome_dir / "tools"
    if tools_dir.exists():
        for py_file in sorted(tools_dir.glob("*.py")):
            spec = importlib.util.spec_from_file_location(py_file.stem, py_file)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if hasattr(mod, "run"):
                    tools[py_file.stem] = {
                        "fn": mod.run,
                        "doc": (mod.__doc__ or py_file.stem).strip(),
                    }
    return tools


def _tool_declarations(tools: dict[str, Any]) -> list[dict[str, Any]]:
    decls = [
        {
            "type": "function",
            "function": {
                "name": "run_sql",
                "description": tools.get("run_sql", {}).get("doc", "Execute read-only DuckDB SQL."),
                "parameters": {
                    "type": "object",
                    "properties": {"sql": {"type": "string", "description": "DuckDB SQL query"}},
                    "required": ["sql"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "describe_table",
                "description": tools.get("describe_table", {}).get("doc", "List tables or describe a table."),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "table_name": {"type": "string", "description": "Table name, or empty to list tables"}
                    },
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "sample_rows",
                "description": tools.get("sample_rows", {}).get("doc", "Sample rows from a table."),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "table_name": {"type": "string", "description": "Table name"},
                        "limit": {"type": "integer", "description": "Number of rows (1-20)"},
                    },
                    "required": ["table_name"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "write_lesson",
                "description": "Append a short rule to genome/memory/lessons.md.",
                "parameters": {
                    "type": "object",
                    "properties": {"lesson": {"type": "string", "description": "Concise rule to remember"}},
                    "required": ["lesson"],
                },
            },
        },
    ]
    for name, meta in tools.items():
        if name not in {"run_sql", "describe_table", "sample_rows"}:
            decls.append({
                "type": "function",
                "function": {
                    "name": name,
                    "description": meta["doc"],
                    "parameters": {
                        "type": "object",
                        "properties": {"arg": {"type": "string", "description": "Optional argument"}},
                    },
                },
            })
    return decls


_TOKEN_LOCK = threading.Lock()
_TOKEN_HISTORY: deque[tuple[float, int]] = deque()


def _pace_tpm(estimated_tokens: int = 1800) -> None:
    tpm_limit = int(os.environ.get("GROQ_TPM_LIMIT", "7200"))
    while True:
        with _TOKEN_LOCK:
            now = time.monotonic()
            while _TOKEN_HISTORY and now - _TOKEN_HISTORY[0][0] >= 60.0:
                _TOKEN_HISTORY.popleft()
            used = sum(t for _, t in _TOKEN_HISTORY)
            if used + estimated_tokens <= tpm_limit or not _TOKEN_HISTORY:
                return
            sleep_for = 60.0 - (now - _TOKEN_HISTORY[0][0]) + 0.25
        time.sleep(max(0.25, sleep_for))


def _record_tokens(tokens: int) -> None:
    with _TOKEN_LOCK:
        _TOKEN_HISTORY.append((time.monotonic(), max(1, tokens)))


def _parse_retry_delay(err: urllib.error.HTTPError, body: str) -> float:
    retry_hdr = err.headers.get("Retry-After") if err.headers else None
    if retry_hdr:
        try:
            return float(retry_hdr) + 0.5
        except ValueError:
            pass
    m_min = re.search(r"try again in (?:([0-9]+)m)?([0-9.]+)\s*(ms|s)", body, re.IGNORECASE)
    if m_min:
        mins = float(m_min.group(1) or 0)
        val = float(m_min.group(2))
        secs = val / 1000.0 if m_min.group(3).lower() == "ms" else val
        return mins * 60.0 + secs + 1.0
    return 0.0


def _call_groq(
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tool_decls: list[dict[str, Any]],
) -> dict[str, Any]:
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = {
        "model": model,
        "messages": messages,
        "tools": tool_decls,
        "tool_choice": "auto",
        "temperature": 0.0,
    }
    data = json.dumps(payload, default=str).encode("utf-8")
    est_tokens = max(800, len(data) // 3)
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "curl/8.5.0",
        },
        method="POST",
    )
    for attempt in range(5):
        _pace_tpm(est_tokens)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                out = json.loads(resp.read().decode("utf-8"))
                used = int(out.get("usage", {}).get("total_tokens", est_tokens))
                _record_tokens(used)
                return out
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if e.code == 400 and "tool_use_failed" in body:
                try:
                    err_obj = json.loads(body).get("error", {})
                    fg = err_obj.get("failed_generation", "")
                    if fg:
                        return {"choices": [{"message": {"role": "assistant", "content": fg}}]}
                except Exception:
                    pass
            if e.code in (429, 500, 503) and attempt < 4:
                parsed = _parse_retry_delay(e, body)
                backoff = min(20.0, 1.5 * (1.5 ** attempt))
                wait_s = max(parsed, backoff) + random.uniform(0.2, 0.8)
                time.sleep(min(wait_s, 300.0))
                continue
            raise RuntimeError(f"Groq HTTP {e.code}: {body[:300]}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < 4:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError(f"Groq network/timeout error: {e}") from e
    raise RuntimeError("Groq request failed after retries")


def _extract_json_answer(text: str) -> tuple[str, str]:
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            return str(obj.get("sql", "")), str(obj.get("answer", ""))
        except json.JSONDecodeError:
            pass
    sql_m = re.search(r"```sql\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if sql_m:
        return sql_m.group(1).strip(), text
    return "", text


def answer_question(
    question: str,
    genome_dir: Path = DEFAULT_GENOME,
    db_path: Path = DEFAULT_DB,
) -> dict[str, Any]:
    load_env()
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not set in .env or environment")
    model = os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b").strip()

    system_prompt = load_genome_prompt(genome_dir)
    tools = load_tools(genome_dir)
    tool_decls = _tool_declarations(tools)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]
    tool_calls_count = 0
    last_sql = ""

    for _ in range(MAX_STEPS):
        resp = _call_groq(api_key, model, messages, tool_decls)
        msg = resp.get("choices", [{}])[0].get("message", {})
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            sql, ans = _extract_json_answer(msg.get("content", ""))
            return {
                "sql": sql or last_sql,
                "answer": ans,
                "tool_calls": tool_calls_count,
            }

        for tc in tool_calls:
            tool_calls_count += 1
            fn = tc.get("function", {})
            name = fn.get("name", "")
            raw_args = fn.get("arguments", "{}")
            try:
                args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
            except json.JSONDecodeError:
                args = {}

            if name == "write_lesson":
                lessons_path = genome_dir / "memory" / "lessons.md"
                lessons_path.parent.mkdir(parents=True, exist_ok=True)
                with open(lessons_path, "a", encoding="utf-8") as f:
                    f.write(f"- {str(args.get('lesson', '')).strip()}\n")
                result = {"status": "ok"}
            elif name in tools:
                if name == "run_sql":
                    last_sql = str(args.get("sql", ""))
                try:
                    result = tools[name]["fn"](str(db_path), **args)
                except Exception as exc:
                    result = {"error": str(exc)}
            else:
                result = {"error": f"unknown tool: {name}"}

            messages.append({
                "role": "tool",
                "tool_call_id": tc.get("id", ""),
                "content": json.dumps(result, default=str),
            })

    return {"sql": last_sql, "answer": "max_steps_reached", "tool_calls": tool_calls_count}


def score_split(
    split: str,
    genome_dir: Path = DEFAULT_GENOME,
    db_path: Path = DEFAULT_DB,
    cache_path: Path | None = None,
    questions_file: Path | None = None,
) -> dict[str, Any]:
    eval_path = questions_file if questions_file else (ROOT / "eval" / f"{split}.jsonl")
    questions = [json.loads(line) for line in eval_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    cached: dict[str, dict[str, Any]] = {}
    if cache_path and cache_path.exists():
        for line in cache_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                cached[item["id"]] = item

    passed = 0
    failed_ids = []
    total_tool_calls = 0
    details = []
    t0 = time.time()

    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)

    for q in questions:
        qid = q["id"]
        if qid in cached:
            item = cached[qid]
        else:
            res = answer_question(q["question"], genome_dir=genome_dir, db_path=db_path)
            chk = check_sql(qid, res["sql"], split=split, db_path=db_path)
            item = {
                "id": qid,
                "passed": chk["passed"],
                "reason": chk["reason"],
                "sql": res["sql"],
                "tool_calls": res["tool_calls"],
            }
            if cache_path:
                with open(cache_path, "a", encoding="utf-8") as cf:
                    cf.write(json.dumps(item) + "\n")

        total_tool_calls += item["tool_calls"]
        if item["passed"]:
            passed += 1
        else:
            failed_ids.append(qid)
        details.append(item)

    return {
        "split": split,
        "score": round(passed / len(questions), 4) if questions else 0.0,
        "passed": passed,
        "total": len(questions),
        "failed": failed_ids,
        "tool_calls": total_tool_calls,
        "wall_ms": int((time.time() - t0) * 1000),
        "details": details,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--question", type=str, help="Question ID (e.g. t01) or plain-English question")
    parser.add_argument("--score", choices=["train", "holdout"], help="Score a full split")
    parser.add_argument("--genome", type=Path, default=DEFAULT_GENOME)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--questions-file", type=Path, default=None)
    parser.add_argument("--out", type=Path, help="Optional JSON output path")
    args = parser.parse_args()

    if args.score:
        summary = score_split(args.score, genome_dir=args.genome, db_path=args.db, questions_file=args.questions_file)
        print(json.dumps({k: v for k, v in summary.items() if k != "details"}, indent=2))
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    elif args.question:
        res = answer_question(args.question, genome_dir=args.genome, db_path=args.db)
        print(json.dumps(res, indent=2))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
