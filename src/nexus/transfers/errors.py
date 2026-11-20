"""Erros de domínio das transferências; a API traduz cada um num status HTTP."""

from uuid import UUID


class TransferError(Exception):
    pass


class AccountNotFoundError(TransferError):
    def __init__(self, account_id: UUID) -> None:
        super().__init__(f"conta {account_id} não encontrada")
        self.account_id = account_id


class InvalidTransferError(TransferError):
    """Pedido recusado sem gravar nada (não é sinal de risco)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class IdempotencyConflictError(TransferError):
    def __init__(self, key: str) -> None:
        super().__init__(f"a chave de idempotência {key!r} já foi usada com outro pedido")
        self.key = key
