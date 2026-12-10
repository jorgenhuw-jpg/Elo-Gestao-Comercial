"""Valores monetários são convertidos para centavos no servidor."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

MAX_MONEY_CENTS = 9_000_000_000_000  # R$ 90 bilhões; cabe com folga nos cálculos SQLite.

def cents(value):
    raw = str(value if value is not None else "0").strip()
    if len(raw) > 32:
        raise ValueError("Informe um valor monetário válido.")
    try:
        amount = Decimal(raw.replace(",", ".")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, AttributeError, ValueError):
        raise ValueError("Informe um valor monetário válido.")
    if not amount.is_finite():
        raise ValueError("Informe um valor monetário válido.")
    if amount < 0:
        raise ValueError("O valor não pode ser negativo.")
    result = int(amount * 100)
    if result > MAX_MONEY_CENTS:
        raise ValueError("O valor informado ultrapassa o limite permitido.")
    return result

def fmt(cents_value):
    return f"R$ {Decimal(cents_value) / 100:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
