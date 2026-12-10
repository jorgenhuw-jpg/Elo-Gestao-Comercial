"""Validação de unidades de estoque inteiras."""
import re


def whole_units(value, label="Quantidade"):
    """Converte entrada em unidades inteiras sem aceitar arredondamento implícito."""
    raw = str(value if value is not None else "").strip()
    if not re.fullmatch(r"\d{1,9}", raw):
        raise ValueError(f"{label} deve ser um número inteiro, sem casas decimais.")
    return int(raw)
