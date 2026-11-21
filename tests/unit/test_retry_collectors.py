from collections import Counter

from nexus.db import retry
from nexus.db.retry import collect_retries


def test_nested_collectors_register_and_unregister_by_identity() -> None:
    with collect_retries() as outer:
        with collect_retries() as inner:
            retry._record("retry", 1213)
            assert outer.retries == inner.retries == Counter({1213: 1})
        assert any(c is outer for c in retry._collectors)
        assert not any(c is inner for c in retry._collectors)
        retry._record("retry", 1205)
    assert outer.retries == Counter({1213: 1, 1205: 1})
    assert inner.retries == Counter({1213: 1})
    assert retry._collectors == []
