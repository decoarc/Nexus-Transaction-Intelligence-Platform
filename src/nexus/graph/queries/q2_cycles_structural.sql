WITH RECURSIVE pairs (src, dst)
AS (
    -- mesma definição da visão graph_transfer_pairs: o par existe na janela se
    -- last_at >= :start e first_at < :end, agregando TODAS as transferências posted do par
    SELECT t.source_account_id, t.destination_account_id
    FROM transfers t
    WHERE t.status = 'posted' AND t.source_account_id <> :sys AND t.destination_account_id <> :sys
    GROUP BY t.source_account_id, t.destination_account_id
    HAVING MAX(t.created_at) >= :start AND MIN(t.created_at) < :end
),
paths (origin, current, depth, accounts, closed)
AS (
    SELECT pr.src, pr.dst, 1,
           CAST(IF(pr.dst = pr.src, CONCAT(',', pr.src, ','),
                   CONCAT(',', pr.src, ',', pr.dst, ',')) AS CHAR(512)),
           pr.dst = pr.src
    FROM pairs pr
    WHERE pr.src IN :seeds
    UNION ALL
    SELECT p.origin, pr.dst, p.depth + 1,
           IF(pr.dst = p.origin, p.accounts, CONCAT(p.accounts, pr.dst, ',')),
           pr.dst = p.origin
    FROM paths p
    JOIN pairs pr ON pr.src = p.current
    WHERE p.closed = 0 AND p.depth < :k
      AND (
          (pr.dst = p.origin AND p.depth + 1 = :k)
          OR (p.depth + 1 < :k
              AND LOCATE(CONCAT(',', pr.dst, ','), p.accounts) = 0)
      )
)
SELECT origin, depth, accounts
FROM paths
WHERE closed = 1 AND depth = :k
ORDER BY origin, accounts
