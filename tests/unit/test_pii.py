import pytest

from nexus.pii import hash_fingerprint, hash_identifier, normalize_identifier

P = "pepper-de-teste-0123456789"


def test_phone_formatting_does_not_change_hash() -> None:
    a = hash_identifier("phone", "+55 (11) 98888-7777", P)
    assert a == hash_identifier("phone", "5511988887777", P)


def test_email_is_case_insensitive() -> None:
    assert hash_identifier("email", " Ana@X.com ", P) == hash_identifier("email", "ana@x.com", P)


def test_address_ignores_accents_case_and_spacing() -> None:
    a = hash_identifier("address", "Rua  São João, 10", P)
    assert a == hash_identifier("address", "rua sao joao, 10", P)


def test_ip_is_canonicalized() -> None:
    assert normalize_identifier("ip", "2001:0db8:0000::0001") == "2001:db8::1"


def test_same_value_different_type_differs() -> None:
    assert hash_identifier("phone", "123", P) != hash_identifier("address", "123", P)


def test_pepper_changes_hash() -> None:
    assert hash_identifier("email", "a@b.c", P) != hash_identifier("email", "a@b.c", P + "x")


def test_hash_is_32_bytes() -> None:
    assert len(hash_identifier("email", "a@b.c", P)) == 32
    assert len(hash_fingerprint("device-abc", P)) == 32


def test_empty_pepper_raises() -> None:
    with pytest.raises(ValueError):
        hash_identifier("email", "a@b.c", "")
    with pytest.raises(ValueError):
        hash_fingerprint("device-abc", "")
