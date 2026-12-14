"""List all tables or describe columns of a specific table."""

import duckdb


def run(db_path: str, table_name: str = "") -> dict:
    """List tables if table_name is empty, otherwise describe columns of table_name."""
    try:
        con = duckdb.connect(db_path, read_only=True)
        if not table_name:
            tables = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
            con.close()
            return {"tables": tables}
        escaped = table_name.replace('"', '""')
        cols = con.execute(f'DESCRIBE "{escaped}"').fetchall()
        con.close()
        return {"table": table_name, "columns": [{"name": c[0], "type": c[1]} for c in cols]}
    except Exception as exc:
        return {"error": str(exc)}
