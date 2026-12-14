from eval.checker import check_sql, compare_results


def test_compare_unordered():
    ok, _ = compare_results([[2, "b"], [1, "a"]], [[1, "a"], [2, "b"]], ordered=False)
    assert ok


def test_compare_ordered_fails_when_swapped():
    ok, reason = compare_results([[2, "b"], [1, "a"]], [[1, "a"], [2, "b"]], ordered=True)
    assert not ok
    assert "row_0_mismatch" in reason


def test_check_sql_t01_exact():
    res = check_sql(
        "t01",
        """
        WITH d AS (
            SELECT order_id, amount_cents
            FROM orders
            QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY updated_at DESC) = 1
        )
        SELECT ROUND(SUM(amount_cents) / 100.0, 2) FROM d
        """,
        split="train",
    )
    assert res["passed"], res
