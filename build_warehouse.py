"""Generate the messy DuckDB warehouse and deterministic train/holdout eval sets."""

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
EVAL_DIR = ROOT / "eval"
GOLD_DIR = EVAL_DIR / "gold"
DB_PATH = DATA_DIR / "warehouse.duckdb"


def _format_messy_date(d: date, rng: random.Random) -> str:
    fmt = rng.choice(["iso", "dmy", "mdy2"])
    if fmt == "iso":
        return d.strftime("%Y-%m-%d")
    if fmt == "dmy":
        return d.strftime("%d/%m/%Y")
    return d.strftime("%m-%d-%y")


def build_database(seed: int = 42) -> None:
    rng = random.Random(seed)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    con = duckdb.connect(str(DB_PATH))

    con.execute("""
        CREATE TABLE customers (
            customer_id INTEGER,
            name VARCHAR,
            email VARCHAR,
            status VARCHAR,
            signup_date VARCHAR,
            country VARCHAR
        );
    """)

    con.execute("""
        CREATE TABLE products (
            product_id INTEGER,
            sku VARCHAR,
            name VARCHAR,
            category VARCHAR,
            unit_price_cents INTEGER
        );
    """)

    con.execute("""
        CREATE TABLE orders (
            order_id INTEGER,
            customer_id INTEGER,
            product_id INTEGER,
            quantity INTEGER,
            amount_cents INTEGER,
            order_date VARCHAR,
            updated_at TIMESTAMP
        );
    """)

    con.execute("""
        CREATE TABLE payments (
            payment_id INTEGER,
            order_id INTEGER,
            amount DOUBLE,
            method VARCHAR,
            "date" VARCHAR
        );
    """)

    # Intentional trailing space in table name
    con.execute("""
        CREATE TABLE "refunds " (
            refund_id INTEGER,
            order_id INTEGER,
            amount_dollars DOUBLE,
            reason VARCHAR,
            "date" VARCHAR
        );
    """)

    # 1. Customers (120 rows)
    active_variants = ["Active", "active", "ACTIVE", "Active "]
    inactive_variants = ["Inactive", "inactive", "Churned"]
    countries = ["US", "UK", "CA", "DE", "IN"]
    customers = []
    for cid in range(1, 121):
        is_active = rng.random() < 0.72
        status = rng.choice(active_variants if is_active else inactive_variants)
        sdate = date(2024, 1, 1) + timedelta(days=rng.randint(0, 360))
        customers.append((
            cid,
            f"Customer {cid:03d}",
            f"user{cid}@example.com",
            status,
            _format_messy_date(sdate, rng),
            rng.choice(countries),
        ))
    con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?)", customers)

    # 2. Products (30 rows, ~1/3 NULL category)
    categories = ["Electronics", "Home", "Apparel", "Books"]
    products = []
    for pid in range(1, 31):
        cat = None if pid % 3 == 0 else rng.choice(categories)
        price_cents = rng.choice([1299, 2499, 4999, 7999, 14999, 29999])
        products.append((
            pid,
            f"SKU-{pid:04d}",
            f"Product {pid:02d}",
            cat,
            price_cents,
        ))
    con.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)", products)

    # 3. Orders (500 unique orders + ~35 duplicates differing only by updated_at)
    # ~4% of orders point to non-existent customer_ids (9001..9020)
    orders = []
    order_meta = {}
    base_start = date(2025, 1, 1)
    for oid in range(1, 501):
        if rng.random() < 0.04:
            cid = rng.randint(9001, 9020)
        else:
            cid = rng.randint(1, 120)
        pid = rng.randint(1, 30)
        qty = rng.randint(1, 4)
        unit_price = products[pid - 1][4]
        amount_cents = qty * unit_price
        odate = base_start + timedelta(days=rng.randint(0, 179))
        odate_str = _format_messy_date(odate, rng)
        ts1 = datetime(2025, odate.month, odate.day, rng.randint(8, 18), rng.randint(0, 59))
        orders.append((oid, cid, pid, qty, amount_cents, odate_str, ts1))
        order_meta[oid] = (cid, pid, amount_cents, odate)

        # ~7% duplicate rows differing only by updated_at
        if rng.random() < 0.07:
            ts2 = ts1 + timedelta(hours=rng.randint(1, 48))
            orders.append((oid, cid, pid, qty, amount_cents, odate_str, ts2))

    con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", orders)

    # 4. Payments (in dollars, ~92% of orders paid)
    methods = ["card", "bank_transfer", "wallet"]
    payments = []
    pay_id = 1
    for oid, (_, _, amount_cents, odate) in order_meta.items():
        if rng.random() < 0.92:
            pdate = odate + timedelta(days=rng.randint(0, 3))
            payments.append((
                pay_id,
                oid,
                round(amount_cents / 100.0, 2),
                rng.choice(methods),
                _format_messy_date(pdate, rng),
            ))
            pay_id += 1
    con.executemany("INSERT INTO payments VALUES (?, ?, ?, ?, ?)", payments)

    # 5. Refunds in "refunds " (~10% of orders)
    reasons = ["damaged", "late_delivery", "changed_mind"]
    refunds = []
    ref_id = 1
    for oid, (_, _, amount_cents, odate) in order_meta.items():
        if rng.random() < 0.10:
            rdate = odate + timedelta(days=rng.randint(1, 14))
            refunds.append((
                ref_id,
                oid,
                round(amount_cents / 100.0, 2),
                rng.choice(reasons),
                _format_messy_date(rdate, rng),
            ))
            ref_id += 1
    con.executemany('INSERT INTO "refunds " VALUES (?, ?, ?, ?, ?)', refunds)

    con.close()


# Shared CTEs for gold queries so every gold answer is exact and consistent
DEDUP_ORDERS_CTE = """
WITH dedup_orders AS (
    SELECT order_id, customer_id, product_id, quantity, amount_cents, order_date,
           COALESCE(
               TRY_STRPTIME(order_date, '%Y-%m-%d'),
               TRY_STRPTIME(order_date, '%d/%m/%Y'),
               TRY_STRPTIME(order_date, '%m-%d-%y')
           )::DATE AS parsed_date
    FROM orders
    QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY updated_at DESC) = 1
)
"""

TRAIN_QUESTIONS = [
    {
        "id": "t01",
        "question": "What is the total deduplicated order revenue in dollars?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(SUM(amount_cents) / 100.0, 2) AS total_revenue_dollars
            FROM dedup_orders
        """,
    },
    {
        "id": "t02",
        "question": "How many distinct active customers are there (case-insensitive, ignoring trailing spaces)?",
        "ordered": False,
        "sql": """
            SELECT COUNT(DISTINCT customer_id) AS active_customers
            FROM customers
            WHERE LOWER(TRIM(status)) = 'active'
        """,
    },
    {
        "id": "t03",
        "question": "Return monthly deduplicated order revenue in dollars (YYYY-MM and revenue_dollars), ordered by month.",
        "ordered": True,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT STRFTIME(parsed_date, '%Y-%m') AS month,
                   ROUND(SUM(amount_cents) / 100.0, 2) AS revenue_dollars
            FROM dedup_orders
            GROUP BY 1
            ORDER BY 1
        """,
    },
    {
        "id": "t04",
        "question": "How many deduplicated orders have an orphan customer_id that does not exist in customers?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT COUNT(*) AS orphan_orders
            FROM dedup_orders o
            LEFT JOIN customers c ON o.customer_id = c.customer_id
            WHERE c.customer_id IS NULL
        """,
    },
    {
        "id": "t05",
        "question": "Top 5 customers by deduplicated order spend in dollars, excluding orphan orders. Return customer_id, name, and spend_dollars, ordered by spend_dollars DESC, customer_id ASC.",
        "ordered": True,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT c.customer_id, c.name, ROUND(SUM(o.amount_cents) / 100.0, 2) AS spend_dollars
            FROM dedup_orders o
            JOIN customers c ON o.customer_id = c.customer_id
            GROUP BY c.customer_id, c.name
            ORDER BY spend_dollars DESC, c.customer_id ASC
            LIMIT 5
        """,
    },
    {
        "id": "t06",
        "question": "Return deduplicated order revenue in dollars by product category, bucketing NULL categories as 'Uncategorized'.",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT COALESCE(p.category, 'Uncategorized') AS category,
                   ROUND(SUM(o.amount_cents) / 100.0, 2) AS revenue_dollars
            FROM dedup_orders o
            JOIN products p ON o.product_id = p.product_id
            GROUP BY 1
        """,
    },
    {
        "id": "t07",
        "question": "What is the total refunded amount in dollars?",
        "ordered": False,
        "sql": """
            SELECT ROUND(SUM(amount_dollars), 2) AS total_refunded_dollars
            FROM "refunds "
        """,
    },
    {
        "id": "t08",
        "question": "What is the refund rate as a percentage of deduplicated orders (rounded to 2 decimal places)?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(100.0 * COUNT(DISTINCT r.order_id) / COUNT(DISTINCT o.order_id), 2) AS refund_rate_pct
            FROM dedup_orders o
            LEFT JOIN "refunds " r ON o.order_id = r.order_id
        """,
    },
    {
        "id": "t09",
        "question": "Total payments in dollars by payment method.",
        "ordered": False,
        "sql": """
            SELECT method, ROUND(SUM(amount), 2) AS total_dollars
            FROM payments
            GROUP BY method
        """,
    },
    {
        "id": "t10",
        "question": "How many deduplicated orders have no matching payment record?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT COUNT(*) AS unpaid_orders
            FROM dedup_orders o
            LEFT JOIN payments p ON o.order_id = p.order_id
            WHERE p.payment_id IS NULL
        """,
    },
    {
        "id": "t11",
        "question": "For each country, return the number of active customers (case-insensitive, trimmed).",
        "ordered": False,
        "sql": """
            SELECT country, COUNT(*) AS active_count
            FROM customers
            WHERE LOWER(TRIM(status)) = 'active'
            GROUP BY country
        """,
    },
    {
        "id": "t12",
        "question": "Return the net revenue in dollars (deduplicated order revenue minus total refunds).",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND((SELECT SUM(amount_cents) / 100.0 FROM dedup_orders) - (SELECT SUM(amount_dollars) FROM "refunds "), 2) AS net_revenue_dollars
        """,
    },
    {
        "id": "t13",
        "question": "Which month (YYYY-MM) had the highest deduplicated order count? Return month and order_count.",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT STRFTIME(parsed_date, '%Y-%m') AS month, COUNT(*) AS order_count
            FROM dedup_orders
            GROUP BY 1
            ORDER BY order_count DESC, month ASC
            LIMIT 1
        """,
    },
    {
        "id": "t14",
        "question": "Return the count of duplicate rows in the orders table (extra rows beyond unique order_ids).",
        "ordered": False,
        "sql": """
            SELECT COUNT(*) - COUNT(DISTINCT order_id) AS duplicate_rows
            FROM orders
        """,
    },
    {
        "id": "t15",
        "question": "Average deduplicated order value in dollars (rounded to 2 decimal places).",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(AVG(amount_cents) / 100.0, 2) AS avg_order_dollars
            FROM dedup_orders
        """,
    },
    {
        "id": "t16",
        "question": "Count of refunds by reason.",
        "ordered": False,
        "sql": """
            SELECT reason, COUNT(*) AS refund_count
            FROM "refunds "
            GROUP BY reason
        """,
    },
    {
        "id": "t17",
        "question": "Total deduplicated order revenue in dollars from orphan orders only.",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(SUM(o.amount_cents) / 100.0, 2) AS orphan_revenue_dollars
            FROM dedup_orders o
            LEFT JOIN customers c ON o.customer_id = c.customer_id
            WHERE c.customer_id IS NULL
        """,
    },
    {
        "id": "t18",
        "question": "How many products have a NULL category?",
        "ordered": False,
        "sql": """
            SELECT COUNT(*) AS null_category_products
            FROM products
            WHERE category IS NULL
        """,
    },
    {
        "id": "t19",
        "question": "Total payments in dollars made in 2025-03 (using the payment date column).",
        "ordered": False,
        "sql": """
            WITH p_dates AS (
                SELECT amount,
                       COALESCE(
                           TRY_STRPTIME("date", '%Y-%m-%d'),
                           TRY_STRPTIME("date", '%d/%m/%Y'),
                           TRY_STRPTIME("date", '%m-%d-%y')
                       )::DATE AS parsed_date
                FROM payments
            )
            SELECT ROUND(SUM(amount), 2) AS march_payments_dollars
            FROM p_dates
            WHERE STRFTIME(parsed_date, '%Y-%m') = '2025-03'
        """,
    },
    {
        "id": "t20",
        "question": "Top 3 products by total deduplicated quantity sold. Return product_id, name, and total_qty ordered by total_qty DESC, product_id ASC.",
        "ordered": True,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT p.product_id, p.name, SUM(o.quantity) AS total_qty
            FROM dedup_orders o
            JOIN products p ON o.product_id = p.product_id
            GROUP BY p.product_id, p.name
            ORDER BY total_qty DESC, p.product_id ASC
            LIMIT 3
        """,
    },
]

HOLDOUT_QUESTIONS = [
    {
        "id": "h01",
        "question": "What is the total deduplicated order revenue in dollars for active customers only (case-insensitive, trimmed)?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(SUM(o.amount_cents) / 100.0, 2) AS active_revenue_dollars
            FROM dedup_orders o
            JOIN customers c ON o.customer_id = c.customer_id
            WHERE LOWER(TRIM(c.status)) = 'active'
        """,
    },
    {
        "id": "h02",
        "question": "Return monthly refund totals in dollars (YYYY-MM and refund_dollars), ordered by month.",
        "ordered": True,
        "sql": """
            WITH r_dates AS (
                SELECT amount_dollars,
                       COALESCE(
                           TRY_STRPTIME("date", '%Y-%m-%d'),
                           TRY_STRPTIME("date", '%d/%m/%Y'),
                           TRY_STRPTIME("date", '%m-%d-%y')
                       )::DATE AS parsed_date
                FROM "refunds "
            )
            SELECT STRFTIME(parsed_date, '%Y-%m') AS month,
                   ROUND(SUM(amount_dollars), 2) AS refund_dollars
            FROM r_dates
            GROUP BY 1
            ORDER BY 1
        """,
    },
    {
        "id": "h03",
        "question": "How many distinct customers placed at least one deduplicated order (excluding orphan customer_ids)?",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT COUNT(DISTINCT c.customer_id) AS ordering_customers
            FROM dedup_orders o
            JOIN customers c ON o.customer_id = c.customer_id
        """,
    },
    {
        "id": "h04",
        "question": "Deduplicated order count by product category, bucketing NULL as 'Uncategorized'.",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT COALESCE(p.category, 'Uncategorized') AS category,
                   COUNT(*) AS order_count
            FROM dedup_orders o
            JOIN products p ON o.product_id = p.product_id
            GROUP BY 1
        """,
    },
    {
        "id": "h05",
        "question": "Total payments in dollars for orders that were NOT refunded.",
        "ordered": False,
        "sql": """
            SELECT ROUND(SUM(p.amount), 2) AS non_refunded_payments_dollars
            FROM payments p
            LEFT JOIN "refunds " r ON p.order_id = r.order_id
            WHERE r.refund_id IS NULL
        """,
    },
    {
        "id": "h06",
        "question": "Top 3 countries by deduplicated order revenue in dollars (excluding orphan orders). Return country and revenue_dollars ordered by revenue_dollars DESC, country ASC.",
        "ordered": True,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT c.country, ROUND(SUM(o.amount_cents) / 100.0, 2) AS revenue_dollars
            FROM dedup_orders o
            JOIN customers c ON o.customer_id = c.customer_id
            GROUP BY c.country
            ORDER BY revenue_dollars DESC, c.country ASC
            LIMIT 3
        """,
    },
    {
        "id": "h07",
        "question": "How many customers are NOT active (case-insensitive, trimmed)?",
        "ordered": False,
        "sql": """
            SELECT COUNT(*) AS non_active_customers
            FROM customers
            WHERE LOWER(TRIM(status)) <> 'active'
        """,
    },
    {
        "id": "h08",
        "question": "Total deduplicated order revenue in dollars in Q1 2025 (Jan, Feb, Mar).",
        "ordered": False,
        "sql": DEDUP_ORDERS_CTE + """
            SELECT ROUND(SUM(amount_cents) / 100.0, 2) AS q1_revenue_dollars
            FROM dedup_orders
            WHERE parsed_date >= DATE '2025-01-01' AND parsed_date < DATE '2025-04-01'
        """,
    },
    {
        "id": "h09",
        "question": "Average payment amount in dollars by payment method (rounded to 2 decimal places).",
        "ordered": False,
        "sql": """
            SELECT method, ROUND(AVG(amount), 2) AS avg_dollars
            FROM payments
            GROUP BY method
        """,
    },
    {
        "id": "h10",
        "question": "How many orders have a refund amount greater than $100?",
        "ordered": False,
        "sql": """
            SELECT COUNT(*) AS large_refunds
            FROM "refunds "
            WHERE amount_dollars > 100.0
        """,
    },
]


def _serialize_val(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


def generate_eval_sets() -> None:
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    GOLD_DIR.mkdir(parents=True, exist_ok=True)

    con = duckdb.connect(str(DB_PATH), read_only=True)

    for split_name, questions in [("train", TRAIN_QUESTIONS), ("holdout", HOLDOUT_QUESTIONS)]:
        jsonl_path = EVAL_DIR / f"{split_name}.jsonl"
        gold_path = GOLD_DIR / f"{split_name}.json"

        gold_data = {}
        with open(jsonl_path, "w", encoding="utf-8") as f:
            for q in questions:
                f.write(json.dumps({
                    "id": q["id"],
                    "question": q["question"],
                    "ordered": q["ordered"],
                }) + "\n")

                rel = con.execute(q["sql"])
                cols = [d[0] for d in rel.description]
                rows = [[_serialize_val(v) for v in row] for row in rel.fetchall()]
                gold_data[q["id"]] = {
                    "columns": cols,
                    "rows": rows,
                    "ordered": q["ordered"],
                }

        with open(gold_path, "w", encoding="utf-8") as f:
            json.dump(gold_data, f, indent=2)

    con.close()


if __name__ == "__main__":
    build_database()
    generate_eval_sets()
    print(f"Built {DB_PATH}, eval/train.jsonl (20), eval/holdout.jsonl (10).")
