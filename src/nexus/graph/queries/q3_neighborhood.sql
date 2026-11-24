WITH RECURSIVE edges (a_type, a_id, b_type, b_id)
AS (
    -- TransfersTo (visão graph_transfer_pairs): pares posted sem a conta de sistema, nos dois sentidos
    SELECT 'Account', t.source_account_id, 'Account', t.destination_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    UNION DISTINCT
    SELECT 'Account', t.destination_account_id, 'Account', t.source_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    -- Owns: conta <-> cliente (só customer_id não nulo)
    UNION DISTINCT
    SELECT 'Account', a.id, 'Customer', a.customer_id FROM accounts a WHERE a.customer_id IS NOT NULL
    UNION DISTINCT
    SELECT 'Customer', a.customer_id, 'Account', a.id FROM accounts a WHERE a.customer_id IS NOT NULL
    -- Uses: conta <-> dispositivo
    UNION DISTINCT
    SELECT 'Account', ad.account_id, 'Device', ad.device_id FROM account_devices ad
    UNION DISTINCT
    SELECT 'Device', ad.device_id, 'Account', ad.account_id FROM account_devices ad
    -- SharesIdentifier: cliente <-> cliente com o mesmo (type, value_hash), nos dois sentidos
    UNION DISTINCT
    SELECT 'Customer', i1.customer_id, 'Customer', i2.customer_id
    FROM customer_identifiers i1
    JOIN customer_identifiers i2
      ON i1.type = i2.type AND i1.value_hash = i2.value_hash AND i1.customer_id <> i2.customer_id
),
reached (node_type, node_id, distance)
AS (
    -- só se a conta existe (como o MATCH do GQL): conta inexistente devolve nada
    SELECT CAST('Account' AS CHAR(16)), a.id, 0 FROM accounts a WHERE a.id = :account_id
    UNION DISTINCT
    SELECT e.b_type, e.b_id, r.distance + 1
    FROM reached r
    JOIN edges e ON e.a_type = r.node_type AND e.a_id = r.node_id
    WHERE r.distance < :hops
)
SELECT node_type, node_id, MIN(distance) AS distance
FROM reached
GROUP BY node_type, node_id
ORDER BY distance, node_type, node_id
