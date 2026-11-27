WITH RECURSIVE links (a_id, b_id)
AS (
    -- Account-Device-Account (2 arestas = 1 ligação)
    SELECT x.account_id, y.account_id
    FROM account_devices x
    JOIN account_devices y ON y.device_id = x.device_id AND y.account_id <> x.account_id
    WHERE x.account_id <> :sys AND y.account_id <> :sys
    -- Account-Customer-SharesIdentifier-Customer-Account (3 arestas = 1 ligação);
    -- duas contas do MESMO cliente não se ligam por aqui (i1.customer_id <> i2.customer_id)
    UNION DISTINCT
    SELECT a.id, b.id
    FROM customer_identifiers i1
    JOIN customer_identifiers i2
      ON i1.type = i2.type AND i1.value_hash = i2.value_hash AND i1.customer_id <> i2.customer_id
    JOIN accounts a ON a.customer_id = i1.customer_id
    JOIN accounts b ON b.customer_id = i2.customer_id
    WHERE a.id <> :sys AND b.id <> :sys
),
reached (account_id, depth)
AS (
    -- só se a conta existe (como o MATCH do GQL): conta inexistente devolve nada
    SELECT a.id, 0 FROM accounts a WHERE a.id = :account_id
    UNION DISTINCT
    SELECT l.b_id, r.depth + 1
    FROM reached r
    JOIN links l ON l.a_id = r.account_id
    WHERE r.depth < :depth
)
SELECT DISTINCT account_id
FROM reached
ORDER BY account_id
