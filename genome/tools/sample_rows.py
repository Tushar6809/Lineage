"""Sample up to N rows from a table."""

import duckdb


def run(db_path: str, table_name: str, limit: int = 5) -> dict:
    """Return sample rows from table_name."""
    try:
        con = duckdb.connect(db_path, read_only=True)
        escaped = table_name.replace('"', '""')
        lim = max(1, min(int(limit), 20))
        rel = con.execute(f'SELECT * FROM "{escaped}" LIMIT {lim}')
        cols = [d[0] for d in rel.description]
        rows = [list(r) for r in rel.fetchall()]
        con.close()
        return {"table": table_name, "columns": cols, "rows": rows}
    except Exception as exc:
        return {"error": str(exc)}
