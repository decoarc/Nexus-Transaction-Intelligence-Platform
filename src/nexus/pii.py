"""Hash de dados pessoais usados como vínculo entre clientes (spec §5.1, ADR-009).

Os valores nunca são guardados em claro: só o HMAC-SHA256 do valor normalizado, com um
pepper secreto. A normalização faz grafias diferentes do mesmo dado gerarem o mesmo hash.
"""

import hashlib
import hmac
import ipaddress
import re
import unicodedata
from typing import Literal

IdentifierType = Literal["phone", "email", "address", "ip"]


def normalize_identifier(kind: IdentifierType, value: str) -> str:
    if kind == "phone":
        return re.sub(r"\D", "", value)
    if kind == "email":
        return value.strip().lower()
    if kind == "address":
        decomposed = unicodedata.normalize("NFKD", value.casefold())
        no_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
        return " ".join(no_accents.split())
    return ipaddress.ip_address(value.strip()).compressed


def _hmac(message: str, pepper: str) -> bytes:
    if not pepper:
        raise ValueError("pepper vazio: defina NEXUS_PII_PEPPER")
    return hmac.new(pepper.encode(), message.encode(), hashlib.sha256).digest()


def hash_identifier(kind: IdentifierType, value: str, pepper: str) -> bytes:
    return _hmac(f"{kind}:{normalize_identifier(kind, value)}", pepper)


def hash_fingerprint(value: str, pepper: str) -> bytes:
    return _hmac(f"device:{value}", pepper)
