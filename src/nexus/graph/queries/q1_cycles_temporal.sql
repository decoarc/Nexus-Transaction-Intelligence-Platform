
WITH RECURSIVE paths (origin, current, started_at, last_at, depth, accounts, transfer_ids, closed)
AS (
    SELECT t.source_account_id, t.destination_account_id, t.created_at, t.created_at, 1,
           CAST(CONCAT(',', t.source_account_id, ',', t.destination_account_id, ',') AS CHAR(512)),
           CAST(t.id AS CHAR(512)), 0
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys AND t.created_at >= :lookback AND t.created_at < :end
    UNION ALL
    SELECT p.origin, t.destination_account_id, p.started_at, t.created_at, p.depth + 1,
           CONCAT(p.accounts, t.destination_account_id, ','),
           CONCAT(p.transfer_ids, ',', t.id),
           t.destination_account_id = p.origin
    FROM paths p
    JOIN transfers t ON t.source_account_id = p.current
    WHERE p.closed = 0 AND p.depth < :max_length
      AND t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
      AND t.created_at > p.last_at
      AND t.created_at <= p.started_at + INTERVAL :hours HOUR
      AND t.created_at < :end
      AND (
          t.destination_account_id = p.origin
          OR (p.depth + 1 < :max_length
              AND LOCATE(CONCAT(',', t.destination_account_id, ','), p.accounts) = 0)
      )
)
SELECT origin, last_at AS closed_at, depth, accounts, transfer_ids
FROM paths
WHERE closed = 1 AND depth >= :min_length AND last_at >= :start
ORDER BY closed_at, origin
