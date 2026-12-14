"""Finite, rule-based mutation catalogue for Lineage.

No LLM is called to propose mutations: the search is reproducible and the lineage is auditable.
"""

MUTATIONS = [
    {
        "id": "m01_date_parsing",
        "kind": "skill_rewrite",
        "file": "genome/skills/date_handling.md",
        "mode": "replace",
        "rationale": "Parse mixed date formats (ISO, DD/MM/YYYY, MM-DD-YY) with COALESCE(TRY_STRPTIME(...))",
        "content": (
            "# Date Handling\n"
            "Date columns (`orders.order_date`, `customers.signup_date`, `payments.\"date\"`, `\"refunds \".\"date\"`) "
            "store strings in three mixed formats: `YYYY-MM-DD`, `DD/MM/YYYY`, and `MM-DD-YY`.\n"
            "Always parse them with:\n"
            "```sql\n"
            "COALESCE(\n"
            "    TRY_STRPTIME(col, '%Y-%m-%d'),\n"
            "    TRY_STRPTIME(col, '%d/%m/%Y'),\n"
            "    TRY_STRPTIME(col, '%m-%d-%y')\n"
            ")::DATE\n"
            "```\n"
            "Quote columns literally named `\"date\"`.\n"
        ),
    },
    {
        "id": "m02_dedupe_orders",
        "kind": "skill_rewrite",
        "file": "genome/skills/join_patterns.md",
        "mode": "replace",
        "rationale": "Deduplicate orders by order_id keeping latest updated_at before aggregating or joining",
        "content": (
            "# Join Patterns\n"
            "- `orders` contains duplicate `order_id` rows differing only by `updated_at`. Always deduplicate first:\n"
            "  `SELECT * FROM orders QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY updated_at DESC) = 1`\n"
            "- ~4% of `orders.customer_id` are orphans not present in `customers`. Use `INNER JOIN customers` to exclude orphans, "
            "or `LEFT JOIN customers ... WHERE c.customer_id IS NULL` to count orphans.\n"
        ),
    },
    {
        "id": "m03_schema_hints",
        "kind": "skill_rewrite",
        "file": "genome/skills/schema_notes.md",
        "mode": "replace",
        "rationale": "Document trailing-space table name \"refunds \", cents vs dollars, and quoted \"date\" column",
        "content": (
            "# Schema Notes\n"
            "- Table `\"refunds \"` has a trailing space in its name — always double-quote it: `\"refunds \"`.\n"
            "- `orders.amount_cents` is in **cents** (divide by `100.0` for dollars). `payments.amount` and `\"refunds \".amount_dollars` are already in **dollars**.\n"
            "- `payments.\"date\"` and `\"refunds \".\"date\"` must be double-quoted.\n"
        ),
    },
    {
        "id": "m04_null_and_status",
        "kind": "skill_rewrite",
        "file": "genome/skills/null_rules.md",
        "mode": "replace",
        "rationale": "Normalize customers.status with LOWER(TRIM(status)) and bucket NULL products.category as 'Uncategorized'",
        "content": (
            "# NULL & Normalization Rules\n"
            "- `customers.status` has inconsistent casing and trailing spaces (`Active`, `active`, `ACTIVE`, `Active `). "
            "Always filter with `LOWER(TRIM(status)) = 'active'` (or `<> 'active'`).\n"
            "- `products.category` is NULL for ~1/3 of rows. When grouping by category, use `COALESCE(category, 'Uncategorized')`.\n"
        ),
    },
    {
        "id": "m05_answer_format",
        "kind": "skill_rewrite",
        "file": "genome/skills/answer_format.md",
        "mode": "replace",
        "rationale": "Round dollar amounts to 2 decimal places and return exact requested columns",
        "content": (
            "# Answer Format\n"
            "- Round dollar amounts and percentages to 2 decimal places using `ROUND(..., 2)`.\n"
            "- Return only the exact columns requested, with `ORDER BY` when ranking or listing by month.\n"
            "- Output valid JSON: `{\"sql\": \"...\", \"answer\": \"...\"}`.\n"
        ),
    },
    {
        "id": "m06_profile_column_tool",
        "kind": "tool_add",
        "file": "genome/tools/profile_column.py",
        "mode": "replace",
        "rationale": "Add profile_column tool to inspect distinct values and NULL counts",
        "content": (
            '"""Profile distinct values and NULL count of a column."""\n\n'
            "import duckdb\n\n\n"
            "def run(db_path: str, arg: str = \"\") -> dict:\n"
            '    """Pass arg as \'table_name.column_name\' to see null count and top distinct values."""\n'
            "    try:\n"
            '        if "." not in arg:\n'
            '            return {"error": "Pass arg as table_name.column_name"}\n'
            '        table, col = arg.split(".", 1)\n'
            '        t_esc = table.replace(\'"\', \'""\')\n'
            '        c_esc = col.replace(\'"\', \'""\')\n'
            "        con = duckdb.connect(db_path, read_only=True)\n"
            '        nulls = con.execute(f\'SELECT COUNT(*) FROM "{t_esc}" WHERE "{c_esc}" IS NULL\').fetchone()[0]\n'
            '        vals = con.execute(f\'SELECT "{c_esc}", COUNT(*) AS n FROM "{t_esc}" GROUP BY 1 ORDER BY 2 DESC LIMIT 10\').fetchall()\n'
            "        con.close()\n"
            '        return {"nulls": nulls, "top_values": [[str(v[0]), v[1]] for v in vals]}\n'
            "    except Exception as exc:\n"
            '        return {"error": str(exc)}\n'
        ),
    },
    {
        "id": "m07_prompt_tighten",
        "kind": "prompt_edit",
        "file": "genome/prompt.md",
        "mode": "replace",
        "rationale": "Tighten prompt to verify SQL with run_sql before returning final JSON",
        "content": (
            "You are a precise DuckDB data analyst.\n"
            "Follow all rules in your skills and lessons. Always test your final query with `run_sql` "
            "before returning your answer, and keep within 6 tool calls.\n\n"
            "Return ONLY a JSON object:\n"
            '{"sql": "<your final DuckDB SQL query>", "answer": "<short plain-English answer>"}\n'
        ),
    },
    {
        "id": "m08_lesson_cents",
        "kind": "lesson_add",
        "file": "genome/memory/lessons.md",
        "mode": "append",
        "rationale": "Remind solver that orders.amount_cents is in cents while payments.amount is in dollars",
        "content": "- `orders.amount_cents` is in cents (divide by 100.0); `payments.amount` and `\"refunds \".amount_dollars` are in dollars.\n",
    },
    {
        "id": "m09_lesson_dedupe",
        "kind": "lesson_add",
        "file": "genome/memory/lessons.md",
        "mode": "append",
        "rationale": "Remind solver to deduplicate orders by order_id using latest updated_at",
        "content": "- Deduplicate `orders` with `QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY updated_at DESC) = 1`.\n",
    },
    {
        "id": "m10_lesson_refunds_space",
        "kind": "lesson_add",
        "file": "genome/memory/lessons.md",
        "mode": "append",
        "rationale": "Remind solver that refunds table has a trailing space: \"refunds \"",
        "content": "- The refunds table name has a trailing space: always quote it as `\"refunds \"`.\n",
    },
]
