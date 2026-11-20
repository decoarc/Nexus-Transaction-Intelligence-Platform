"""Relatório de precisão e recall das regras contra o ground truth do gerador (spec §6 Módulo C,
benchmark 6).

Os números principais vêm dos alertas gravados pelas versões ativas; a sensibilidade roda as
consultas puras com o limite trocado, sem gravar nada. O texto é determinístico: mesma base,
mesmo relatório.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Connection, Engine, select, text

from nexus.db.schema import risk_rules
from nexus.risk.catalog import CATALOG
from nexus.risk.detect import RULES, data_period

Unit = Literal["account", "customer"]


@dataclass(frozen=True, slots=True)
class Target:
    case_type: str
    roles: frozenset[str]
    unit: Unit


@dataclass(frozen=True, slots=True)
class Metrics:
    alerted: int
    true_positives: int
    relevant: int
    precision: float | None
    recall: float | None


TARGETS: Mapping[str, Target] = {
    "high_frequency": Target("burst", frozenset({"actor"}), "account"),
    "destination_concentration": Target("smurfing", frozenset({"collector"}), "account"),
    "circular_transfer": Target("cycle", frozenset({"member"}), "account"),
    "shared_device": Target("shared_device", frozenset({"member"}), "account"),
    "shared_identifier": Target("shared_identifier", frozenset({"member"}), "customer"),
}

TECHNIQUES: Mapping[str, str] = {
    "high_frequency": "window function `COUNT(*) OVER (... RANGE INTERVAL ... PRECEDING)`",
    "destination_concentration": "origens distintas em 24 h (subconsulta correlacionada)",
    "circular_transfer": "CTE recursiva com caminho acumulado e limite de profundidade",
    "shared_device": "self-join em `account_devices` + `ROW_NUMBER()`",
    "shared_identifier": "self-join em `customer_identifiers` + `ROW_NUMBER()`",
}

SWEEPS: Mapping[str, tuple[str, tuple[int, ...]]] = {
    "high_frequency": ("min_count", (10, 15, 20, 30)),
    "destination_concentration": ("min_sources", (5, 8, 12)),
    "circular_transfer": ("max_hours", (24, 48, 72)),
    "shared_device": ("min_customers", (2, 3, 4)),
    "shared_identifier": ("min_customers", (2, 3, 4)),
}


CUSTOMER_ACCOUNTS = "SELECT COUNT(*) FROM accounts WHERE kind = 'customer'"


_ELIGIBLE = "status = 'posted' AND source_account_id <> 1 AND destination_account_id <> 1"
_IN_CASES = "SELECT account_id FROM ground_truth_case_accounts"

# Pico do ruído: o maior valor que as métricas das regras de velocidade atingem em contas que
# não estão em nenhum cenário plantado.
NOISE_SENDS = f"""
SELECT COALESCE(MAX(n), 0) FROM (
    SELECT COUNT(*) OVER (
        PARTITION BY source_account_id ORDER BY created_at
        RANGE BETWEEN INTERVAL 60 MINUTE PRECEDING AND CURRENT ROW
    ) AS n
    FROM transfers
    WHERE {_ELIGIBLE} AND source_account_id NOT IN ({_IN_CASES})
) AS w
"""

NOISE_SOURCES = f"""
SELECT COALESCE(MAX(n), 0) FROM (
    SELECT (SELECT COUNT(DISTINCT u.source_account_id) FROM transfers u
            WHERE u.destination_account_id = t.destination_account_id
              AND u.status = 'posted' AND u.source_account_id <> 1
              AND u.created_at > t.created_at - INTERVAL 24 HOUR
              AND u.created_at <= t.created_at) AS n
    FROM transfers t
    WHERE t.{_ELIGIBLE.replace(" AND ", " AND t.")}
      AND t.destination_account_id NOT IN ({_IN_CASES})
) AS w
"""


def compute_metrics(alerted: set[int], relevant: set[int]) -> Metrics:
    hits = len(alerted & relevant)
    return Metrics(
        alerted=len(alerted),
        true_positives=hits,
        relevant=len(relevant),
        precision=hits / len(alerted) if alerted else None,
        recall=hits / len(relevant) if relevant else None,
    )


def _to_unit(conn: Connection, accounts: Iterable[int], unit: Unit) -> set[int]:
    ids = set(accounts)
    if unit == "account" or not ids:
        return ids
    rows = conn.execute(
        text("SELECT DISTINCT customer_id FROM accounts WHERE id IN :ids").bindparams(
            ids=tuple(sorted(ids))
        )
    )
    return {int(r[0]) for r in rows}


def _ground_truth(conn: Connection, case_type: str, roles: frozenset[str] | None) -> set[int]:
    sql = (
        "SELECT ca.account_id FROM ground_truth_case_accounts ca"
        " JOIN ground_truth_cases c ON c.id = ca.case_id WHERE c.case_type = :t"
    )
    params: dict[str, object] = {"t": case_type}
    if roles is not None:
        sql += " AND ca.role IN :roles"
        params["roles"] = tuple(sorted(roles))
    stmt = text(sql)
    if roles is not None:
        stmt = stmt.bindparams(roles=params["roles"])
    return {int(r[0]) for r in conn.execute(stmt, {"t": case_type})}


def _alerted_accounts(conn: Connection, code: str) -> set[int]:
    rows = conn.execute(
        text(
            "SELECT DISTINCT a.account_id FROM risk_alerts a"
            " JOIN risk_rules r ON r.id = a.rule_id"
            " WHERE r.code = :code AND r.is_active = 1"
        ),
        {"code": code},
    )
    return {int(r[0]) for r in rows}


def _relevant(conn: Connection, code: str) -> set[int]:
    target = TARGETS[code]
    return _to_unit(conn, _ground_truth(conn, target.case_type, target.roles), target.unit)


def rule_metrics(conn: Connection, code: str) -> Metrics:
    """Precisão e recall dos alertas gravados pela versão ativa da regra."""
    target = TARGETS[code]
    return compute_metrics(
        _to_unit(conn, _alerted_accounts(conn, code), target.unit), _relevant(conn, code)
    )


def _active_version(conn: Connection, code: str) -> tuple[int, dict[str, object]]:
    row = conn.execute(
        select(risk_rules.c.version, risk_rules.c.params).where(
            risk_rules.c.code == code, risk_rules.c.is_active == 1
        )
    ).one_or_none()
    if row is None:
        spec = next(s for s in CATALOG if s.code == code)
        return spec.version, dict(spec.params)
    params = row.params if isinstance(row.params, dict) else {}
    return int(row.version), dict(params)


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%".replace(".", ",")


def _families(conn: Connection) -> set[int]:
    """Contas de clientes que dividem o endereço com outro cliente (famílias legítimas)."""
    rows = conn.execute(
        text(
            "SELECT DISTINCT a.id FROM customer_identifiers ci"
            " JOIN customer_identifiers other ON other.type = 'address'"
            "  AND other.value_hash = ci.value_hash AND other.customer_id <> ci.customer_id"
            " JOIN accounts a ON a.customer_id = ci.customer_id AND a.kind = 'customer'"
            " WHERE ci.type = 'address'"
        )
    )
    return {int(r[0]) for r in rows}


UNIT_LABEL: Mapping[Unit, str] = {"account": "contas", "customer": "clientes"}


def family_false_positives(conn: Connection, code: str) -> int:
    """Falsos positivos da regra que pertencem a famílias, na unidade da regra."""
    unit = TARGETS[code].unit
    alerted = _to_unit(conn, _alerted_accounts(conn, code), unit)
    families = _to_unit(conn, _families(conn), unit)
    return len((alerted & families) - _relevant(conn, code))


def cross_hits(conn: Connection, code: str) -> dict[str, int]:
    """Alertados da regra que estão em cenários de outro tipo (qualquer papel), na unidade da
    regra. Só tipos com pelo menos um acerto, em ordem alfabética."""
    target = TARGETS[code]
    alerted = _to_unit(conn, _alerted_accounts(conn, code), target.unit)
    types = sorted(
        str(r[0]) for r in conn.execute(text("SELECT DISTINCT case_type FROM ground_truth_cases"))
    )
    out: dict[str, int] = {}
    for case_type in types:
        if case_type == target.case_type:
            continue
        hit = alerted & _to_unit(conn, _ground_truth(conn, case_type, None), target.unit)
        if hit:
            out[case_type] = len(hit)
    return out


def _scalar(conn: Connection, sql: str) -> int:
    return int(conn.scalar(text(sql)) or 0)


def build_report(engine: Engine) -> str:
    with engine.connect() as conn:
        return _build(conn)


def _build(conn: Connection) -> str:
    period = data_period(conn)
    seeds = sorted({int(r[0]) for r in conn.execute(text("SELECT seed FROM ground_truth_cases"))})
    cases = conn.execute(
        text("SELECT case_type, COUNT(*) FROM ground_truth_cases GROUP BY case_type ORDER BY 1")
    ).all()
    out: list[str] = [
        "# Precisão e recall das regras de risco",
        "",
        "> Gerado por `uv run poe report`: seed do perfil `small`, detecção sobre o período",
        "> inteiro e este relatório. Mesma seed, mesmo arquivo.",
        ">",
        "> Alertas são sinais para investigação, não prova de fraude.",
        "",
        "## Dados",
        "",
        f"- Seed: {', '.join(map(str, seeds)) or '—'}",
        f"- Clientes: {_scalar(conn, 'SELECT COUNT(*) FROM customers')}",
        f"- Contas de cliente: {_scalar(conn, CUSTOMER_ACCOUNTS)}",
        f"- Transferências: {_scalar(conn, 'SELECT COUNT(*) FROM transfers')}",
        f"- Período analisado (UTC): {period.start:%Y-%m-%d %H:%M} a {period.end:%Y-%m-%d %H:%M}",
        "- Cenários plantados: " + ", ".join(f"{t} ({n})" for t, n in cases),
        "",
        "## Resultado",
        "",
        "Unidade: conta (cliente em `shared_identifier`, porque o identificador é do cliente).",
        "Cada regra é comparada só com o cenário que ela persegue, no papel indicado.",
        "",
        "| Regra | Versão | Técnica | Cenário (papel) | Alertados | VP | Relevantes"
        " | Precisão | Recall |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for code, target in TARGETS.items():
        version, _ = _active_version(conn, code)
        m = rule_metrics(conn, code)
        roles = ", ".join(sorted(target.roles))
        out.append(
            f"| `{code}` | {version} | {TECHNIQUES[code]} | {target.case_type} ({roles})"
            f" | {m.alerted} | {m.true_positives} | {m.relevant}"
            f" | {_pct(m.precision)} | {_pct(m.recall)} |"
        )

    out += [
        "",
        "## Sensibilidade",
        "",
        "Mesma consulta, com o limite principal trocado (nada é gravado). O valor em negrito é o",
        "padrão da versão ativa.",
        "",
    ]
    for code, (param, values) in SWEEPS.items():
        _, params = _active_version(conn, code)
        target = TARGETS[code]
        relevant = _relevant(conn, code)
        out += [f"### `{code}` — `{param}`", "", "| Valor | Alertados | Precisão | Recall |"]
        out.append("| --- | --- | --- | --- |")
        for value in values:
            hits = RULES[code](conn, {**params, param: value}, period)
            m = compute_metrics(_to_unit(conn, (h.account_id for h in hits), target.unit), relevant)
            shown = f"**{value}**" if params.get(param) == value else str(value)
            out.append(f"| {shown} | {m.alerted} | {_pct(m.precision)} | {_pct(m.recall)} |")
        out.append("")

    out += [
        "## Acertos em outros cenários",
        "",
        "Alertas que caem em contas de *outro* tipo de cenário (qualquer papel). Informativo: não",
        "contam como acerto na tabela principal.",
        "",
        "| Regra | Unidade | Outros cenários atingidos |",
        "| --- | --- | --- |",
    ]
    for code, target in TARGETS.items():
        cross = ", ".join(f"{t}: {n}" for t, n in cross_hits(conn, code).items())
        out.append(f"| `{code}` | {UNIT_LABEL[target.unit]} | {cross or '—'} |")

    out += [
        "",
        "## Por que as regras erram",
        "",
        "- **Famílias legítimas.** O gerador cria famílias de 2 a 3 clientes que dividem endereço e"
        " dispositivo, fora do ground truth. Quando chegam a 3 clientes, disparam as regras de"
        " compartilhamento. Falsos positivos que são famílias (na unidade da tabela principal):",
    ]
    for code in ("shared_device", "shared_identifier"):
        fp = rule_metrics(conn, code)
        unit = UNIT_LABEL[TARGETS[code].unit]
        out.append(
            f"  - `{code}`: {family_false_positives(conn, code)} de"
            f" {fp.alerted - fp.true_positives} {unit}"
        )
    out += [
        "- **Conta `system` excluída.** Ela origina o depósito inicial de todas as contas e os"
        " aportes; é interna e não pertence a um cliente, então nenhuma regra a considera.",
        "- **Aporte antes de cada cenário.** Cada conta que age num cenário recebe um aporte da"
        " conta `system` de 1 a 6 h antes (decisão da Fase 1). As regras não usam esse sinal,"
        ' mas uma regra simples de "aporte seguido de envio" o acharia; é um atalho a evitar.',
        "- **Ruído com o mesmo formato.** Clientes comuns também fazem várias transferências"
        " seguidas ou recebem de várias origens; limites mais baixos aumentam o recall às custas"
        " da precisão (ver Sensibilidade).",
        "",
        "## Limites desta medição",
        "",
        "Os números acima medem as regras contra **dados sintéticos**, e o ruído do gerador é",
        "mais calmo do que o de um banco real:",
        "",
        "- Maior número de envios de uma conta em 1 h fora dos cenários:"
        f" {_scalar(conn, NOISE_SENDS)}",
        "- Maior número de origens distintas para uma conta em 24 h fora dos cenários:"
        f" {_scalar(conn, NOISE_SOURCES)}",
        "",
        "Com picos assim, as regras de transferência separam os cenários do ruído com qualquer",
        "limite razoável: precisão e recall de 100% aqui **não** indicam o desempenho em produção,",
        "onde existem contas legítimas de alto volume (empresas, folha de pagamento, lojistas) que",
        "geram falsos positivos nessas regras. Um gerador com esses perfis é o próximo passo para",
        "uma medição mais exigente. Já as regras de compartilhamento mostram o problema real: as",
        "famílias derrubam a precisão, e subir o limite troca precisão por recall.",
        "",
    ]
    return "\n".join(out)
