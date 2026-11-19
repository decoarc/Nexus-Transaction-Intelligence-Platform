"""Invariantes do ledger (spec §5.3, ADR-003), verificados por SQL direto no banco."""

from sqlalchemy import Connection, text

SAMPLE = 10

CHECKS: tuple[tuple[str, str], ...] = (
    (
        "transferências posted sem exatamente débito na origem e crédito no destino",
        """
        SELECT t.id FROM transfers t
        LEFT JOIN ledger_entries e ON e.transfer_id = t.id
        WHERE t.status = 'posted'
        GROUP BY t.id
        HAVING COUNT(e.id) <> 2
            OR SUM(e.account_id = t.source_account_id
                   AND e.amount_cents = -t.amount_cents) <> 1
            OR SUM(e.account_id = t.destination_account_id
                   AND e.amount_cents = t.amount_cents) <> 1
        """,
    ),
    (
        "transferências rejected com partidas",
        """
        SELECT DISTINCT t.id FROM transfers t
        JOIN ledger_entries e ON e.transfer_id = t.id
        WHERE t.status = 'rejected'
        """,
    ),
    (
        "contas com saldo divergente da soma das partidas",
        """
        SELECT a.id FROM accounts a
        LEFT JOIN (
            SELECT account_id, SUM(amount_cents) AS total
            FROM ledger_entries GROUP BY account_id
        ) l ON l.account_id = a.id
        WHERE a.balance_cents <> COALESCE(l.total, 0)
        """,
    ),
    (
        "contas de cliente com saldo negativo",
        "SELECT id FROM accounts WHERE kind = 'customer' AND balance_cents < 0",
    ),
)


def check_ledger(conn: Connection) -> list[str]:
    """Uma descrição por invariante violado (com até 10 ids de exemplo); vazio = ok."""
    violations = []
    for description, sql in CHECKS:
        ids = conn.scalars(text(f"{sql} ORDER BY 1 LIMIT {SAMPLE}")).all()
        if ids:
            violations.append(f"{description}: ids {', '.join(map(str, ids))}")
    return violations
