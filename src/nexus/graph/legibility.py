"""Métrica simples de legibilidade para os textos de consulta (SQL ou GQL)."""

import re
from dataclasses import dataclass

_JOIN = re.compile(r"\bJOIN\b", re.IGNORECASE)
_WITH_RECURSIVE = re.compile(r"\bWITH\s+RECURSIVE\b", re.IGNORECASE)
_COMMENT_PREFIXES = ("--", "#")


@dataclass(frozen=True)
class Legibility:
    lines: int  # linhas não vazias e que não são só comentário
    joins: int  # JOIN (SQL) mais padrões de aresta "-[" (GQL)
    recursive: bool  # contém WITH RECURSIVE
    manual_path_state: bool  # controla caminho manualmente via LOCATE(


def legibility(text: str) -> Legibility:
    lines = 0
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped and not stripped.startswith(_COMMENT_PREFIXES):
            lines += 1
    joins = len(_JOIN.findall(text)) + text.count("-[")
    return Legibility(
        lines=lines,
        joins=joins,
        recursive=_WITH_RECURSIVE.search(text) is not None,
        manual_path_state="LOCATE(" in text.upper(),
    )
