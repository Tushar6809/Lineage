"""Deterministic result-set checker for Lineage. No LLM judge."""

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "warehouse.duckdb"
GOLD_DIR = ROOT / "eval" / "gold"


def _normalize_val(v: Any) -> Any:
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, str):
        return v.strip()
    return v


def _normalize_row(row: list[Any] | tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(_normalize_val(v) for v in row)


def compare_results(
    actual_rows: list[list[Any] | tuple[Any, ...]],
    gold_rows: list[list[Any]],
    ordered: bool = False,
) -> tuple[bool, str]:
    """Compare actual SQL result rows to gold rows."""
    norm_actual = [_normalize_row(r) for r in actual_rows]
    norm_gold = [_normalize_row(r) for r in gold_rows]

    if len(norm_actual) != len(norm_gold):
        return False, f"row_count_mismatch: expected {len(norm_gold)}, got {len(norm_actual)}"

    if ordered:
        for idx, (a, g) in enumerate(zip(norm_actual, norm_gold)):
            if a != g:
                return False, f"row_{idx}_mismatch: expected {g}, got {a}"
        return True, "ok"

    def _sort_key(r: tuple[Any, ...]) -> tuple[str, ...]:
        return tuple("" if x is None else f"{type(x).__name__}:{x}" for x in r)

    if sorted(norm_actual, key=_sort_key) != sorted(norm_gold, key=_sort_key):
        return False, f"set_mismatch: expected {norm_gold[:3]}, got {norm_actual[:3]}"
    return True, "ok"


def check_sql(
    question_id: str,
    sql: str,
    split: str = "train",
    db_path: Path = DEFAULT_DB,
) -> dict[str, Any]:
    """Execute candidate SQL against warehouse.duckdb and compare to gold."""
    gold_path = GOLD_DIR / f"{split}.json"
    with open(gold_path, encoding="utf-8") as f:
        gold_all = json.load(f)

    if question_id not in gold_all:
        return {"passed": False, "reason": f"unknown_question_id: {question_id}"}

    gold = gold_all[question_id]
    if not sql or not sql.strip():
        return {"passed": False, "reason": "empty_sql"}

    try:
        con = duckdb.connect(str(db_path), read_only=True)
        rel = con.execute(sql)
        actual_rows = rel.fetchall()
        con.close()
    except Exception as exc:
        return {"passed": False, "reason": f"sql_error: {exc}"}

    passed, reason = compare_results(
        actual_rows=actual_rows,
        gold_rows=gold["rows"],
        ordered=gold.get("ordered", False),
    )
    return {
        "passed": passed,
        "reason": reason,
        "expected": gold["rows"][:5],
        "actual": [list(r) for r in actual_rows[:5]],
    }
