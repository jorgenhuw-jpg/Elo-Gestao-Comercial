"""Validação de unidades de estoque inteiras."""
import re


def whole_units(value, label="Quantidade"):
    """Converte entrada em unidades inteiras sem aceitar arredondamento implícito."""
    raw = str(value if value is not None else "").strip()
    if raw == "":
        raw = "0"
    if re.fullmatch(r"\d{1,9}", raw):
        return int(raw)
    # Aceita representação inteira vinda de input numérico (ex.: 5.0 / 5,0).
    match = re.fullmatch(r"(\d{1,9})(?:[.,]0+)?", raw)
    if match:
        return int(match.group(1))
    raise ValueError(f"{label} deve ser um número inteiro, sem casas decimais.")
