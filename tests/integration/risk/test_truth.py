import pytest
from sqlalchemy import Engine

from nexus.risk.truth import TruthLabel, label_alerts
from tests.integration import risk_factories as f

pytestmark = pytest.mark.integration


def test_label_states_follow_report_rules(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        ring = [f.account(c) for _ in range(3)]
        burst_actor = f.account(c)
        fam1, fam2 = f.customer(c), f.customer(c)
        fam_acc = f.account(c, fam1)
        f.account(c, fam2)
        f.identifier(c, fam1, "address", b"a" * 32, f.T)
        f.identifier(c, fam2, "address", b"a" * 32, f.T)
        lonely = f.account(c)
        f.ground_truth_case(c, "cycle", {a: "member" for a in ring})
        f.ground_truth_case(c, "burst", {burst_actor: "actor"})
        labels = label_alerts(
            c,
            [
                ("circular_transfer", ring[0]),
                ("circular_transfer", burst_actor),
                ("shared_device", fam_acc),
                ("shared_device", lonely),
            ],
        )
    assert labels == [
        TruthLabel("hit", "cycle", "member"),
        TruthLabel("other_case", "burst", "actor"),
        TruthLabel("family", None, None),
        TruthLabel("false_positive", None, None),
    ]


def test_shared_identifier_labels_by_customer(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        owner = f.customer(c)
        in_case, sibling = f.account(c, owner), f.account(c, owner)
        f.ground_truth_case(c, "shared_identifier", {in_case: "member"})
        labels = label_alerts(c, [("shared_identifier", sibling)])
    assert labels == [TruthLabel("hit", "shared_identifier", "member")]


def test_no_ground_truth_gives_none(clean_db: Engine) -> None:
    with clean_db.begin() as c:
        a = f.account(c)
        assert label_alerts(c, [("circular_transfer", a)]) == [None]
