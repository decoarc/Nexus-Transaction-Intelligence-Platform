from benchmarks.index import ignore_index_hint


def test_hint_goes_after_each_reference_and_alias() -> None:
    rewrite = ignore_index_hint("transfers", ("ix_a", "ix_b"))
    sql = (
        "SELECT * FROM transfers t JOIN accounts a ON a.id = t.x "
        "JOIN transfers AS u ON u.id = t.id JOIN transfers ON 1 "
        "WHERE EXISTS (SELECT 1 FROM transfers_old WHERE 1)"
    )
    assert rewrite(sql) == (
        "SELECT * FROM transfers t IGNORE INDEX (`ix_a`, `ix_b`) JOIN accounts a ON a.id = t.x "
        "JOIN transfers AS u IGNORE INDEX (`ix_a`, `ix_b`) ON u.id = t.id "
        "JOIN transfers IGNORE INDEX (`ix_a`, `ix_b`) ON 1 "
        "WHERE EXISTS (SELECT 1 FROM transfers_old WHERE 1)"
    )


def test_hint_handles_backquotes_and_newlines() -> None:
    rewrite = ignore_index_hint("ledger_entries", ("ix_x",))
    sql = "SELECT 1\nFROM `ledger_entries`\nWHERE 1"
    assert rewrite(sql) == "SELECT 1\nFROM `ledger_entries` IGNORE INDEX (`ix_x`)\nWHERE 1"
