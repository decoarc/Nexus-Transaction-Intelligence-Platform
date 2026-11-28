from nexus.alerts.graph import NodeKey, cap_nodes


def test_cap_keeps_seeds_and_orders_neighbors() -> None:
    seeds: list[NodeKey] = [("Account", 9), ("Device", 1)]
    neighbors: list[NodeKey] = [("Device", 2), ("Account", 5), ("Customer", 3), ("Account", 4)]
    kept, truncated = cap_nodes(seeds, neighbors, limit=4)
    assert kept == [("Account", 9), ("Device", 1), ("Account", 4), ("Account", 5)]
    assert truncated is True


def test_cap_seeds_beyond_limit_are_kept() -> None:
    seeds: list[NodeKey] = [("Account", i) for i in range(5)]
    assert cap_nodes(seeds, [("Account", 99)], limit=3) == (seeds, True)


def test_cap_not_truncated_when_everything_fits() -> None:
    kept, truncated = cap_nodes([("Account", 1)], [("Customer", 2)], limit=3)
    assert (kept, truncated) == ([("Account", 1), ("Customer", 2)], False)
