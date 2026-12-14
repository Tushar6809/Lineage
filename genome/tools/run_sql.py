"""Execute a read-only DuckDB SQL query and return up to 50 rows."""

import duckdb


def run(db_path: str, sql: str) -> dict:
    """Execute a read-only SQL query against the warehouse."""
    try:
        con = duckdb.connect(db_path, read_only=True)
        rel = con.execute(sql)
        cols = [d[0] for d in rel.description] if rel.description else []
        rows = rel.fetchmany(50)
        con.close()
        return {"columns": cols, "rows": [list(r) for r in rows]}
    except Exception as exc:
        return {"error": str(exc)}
