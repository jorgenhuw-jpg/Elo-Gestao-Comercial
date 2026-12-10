"""Regras de venda compartilhadas entre o PDV e o checkout online."""
import re
import secrets
from datetime import date

from .checkouts import CHECKOUT_TTL_SQL
from .stock import whole_units

MAX_SALE_LINES = 100
MAX_SALE_UNITS = 100_000

RESERVED_UNITS_SQL = (
    "SELECT COALESCE(SUM(i.qty),0) FROM payment_checkout_items i "
    "JOIN payment_checkouts c ON c.id=i.checkout_id "
    "WHERE i.product_id=? AND c.status='PENDING' "
    "AND COALESCE(c.expires_at, datetime(c.created_at, ?)) > datetime('now')"
)


def sale_basket(items):
    """Valida a cesta do navegador e devolve {product_id: quantidade}."""
    if not isinstance(items, list) or not items or len(items) > MAX_SALE_LINES:
        raise ValueError(f"Adicione de 1 a {MAX_SALE_LINES} produtos por venda.")
    basket = {}
    total_units = 0
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Os itens da venda são inválidos.")
        raw_id = item.get("id")
        if isinstance(raw_id, bool) or not re.fullmatch(r"[1-9]\d{0,9}", str(raw_id or "")):
            raise ValueError("Produto inválido.")
        product_id = int(raw_id)
        quantity = whole_units(item.get("qty"), "Quantidade")
        if quantity <= 0:
            raise ValueError("Quantidade inválida.")
        basket[product_id] = basket.get(product_id, 0) + quantity
        total_units += quantity
        if total_units > MAX_SALE_UNITS:
            raise ValueError("A quantidade total desta venda ultrapassa o limite permitido.")
    return basket


def reserved_units(db, product_id):
    """Unidades já presas por checkouts de pagamento pendentes e no prazo."""
    return db.execute(RESERVED_UNITS_SQL, (product_id, CHECKOUT_TTL_SQL)).fetchone()[0]


def new_receipt_code():
    """Código comercial curto e único o bastante para o comprovante."""
    return date.today().strftime("%y%m%d") + "-" + secrets.token_hex(3).upper()
