from uuid import uuid4

import pytest
from pydantic import ValidationError

from nexus.transfers.models import TransferRequest, request_hash

A, B = uuid4(), uuid4()


def _req(amount: int = 100, src: object = A, dst: object = B) -> TransferRequest:
    return TransferRequest.model_validate(
        {"source_account_id": src, "destination_account_id": dst, "amount_cents": amount}
    )


def test_request_hash_is_stable_and_order_independent() -> None:
    same = TransferRequest.model_validate(
        {"amount_cents": 100, "destination_account_id": str(B), "source_account_id": str(A)}
    )
    assert request_hash(_req()) == request_hash(same)
    assert len(request_hash(_req())) == 32
    assert request_hash(_req()) != request_hash(_req(amount=101))
    assert request_hash(_req()) != request_hash(_req(src=B, dst=A))


def test_request_rejects_same_account() -> None:
    with pytest.raises(ValidationError):
        _req(src=A, dst=A)


@pytest.mark.parametrize("amount", [0, -1])
def test_request_rejects_non_positive_amount(amount: int) -> None:
    with pytest.raises(ValidationError):
        _req(amount=amount)


def test_request_rejects_amount_above_cap() -> None:
    assert _req(amount=10**12).amount_cents == 10**12
    with pytest.raises(ValidationError):
        _req(amount=10**12 + 1)


def test_request_rejects_float_and_string_amounts() -> None:
    with pytest.raises(ValidationError):
        _req(amount=1.5)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        _req(amount="100")  # type: ignore[arg-type]
