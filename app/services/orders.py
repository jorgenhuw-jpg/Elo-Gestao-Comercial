"""Emissão, consulta e conversão de pedidos (pré-venda)."""
import json
import re
import secrets
from datetime import date

from .checkouts import CHECKOUT_TTL_SQL
from .money import MAX_MONEY_CENTS, cents
from .sales import reserved_units, sale_basket

MAX_ORDER_NOTES = 500


def new_order_code(db):
    """Código comercial do pedido, separado do código do comprovante de venda."""
    for _ in range(5):
        code = "P" + date.today().strftime("%y%m%d") + "-" + secrets.token_hex(3).upper()
        if not db.execute("SELECT 1 FROM orders WHERE order_code=?", (code,)).fetchone():
            return code
    raise ValueError("Não foi possível gerar o código do pedido. Tente novamente.")


def clean_notes(value):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(char for char in text if char >= " " or char == "\n")
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    if len(text) > MAX_ORDER_NOTES:
        raise ValueError(
            f"As observações do pedido devem ter no máximo {MAX_ORDER_NOTES} caracteres."
        )
    return text


def parse_client_id(db, value, require_active=True):
    raw = str(value or "").strip()
    if raw and not re.fullmatch(r"[1-9]\d{0,9}", raw):
        raise ValueError("Cliente inválido.")
    client_id = int(raw) if raw else None
    if client_id and require_active:
        if not db.execute(
            "SELECT id FROM clients WHERE id=? AND active=1", (client_id,)
        ).fetchone():
            raise ValueError("Cliente não encontrado.")
    return client_id


def _totals(db, payload):
    basket = sale_basket(payload.get("items"))
    lines = []
    subtotal = 0
    for product_id, quantity in basket.items():
        product = db.execute(
            "SELECT * FROM products WHERE id=? AND active=1", (product_id,)
        ).fetchone()
        reserved = reserved_units(db, product_id)
        if not product or product["stock"] - reserved < quantity:
            raise ValueError(
                "Produto indisponível, insuficiente ou reservado para pagamento pendente."
            )
        line_total = product["price_cents"] * quantity
        if line_total > MAX_MONEY_CENTS - subtotal:
            raise ValueError("O total do pedido ultrapassa o limite permitido.")
        subtotal += line_total
        lines.append((product, quantity, line_total))
    discount = cents(str(payload.get("discount", 0)))
    if discount > subtotal:
        raise ValueError("Desconto acima do subtotal.")
    return lines, subtotal, discount, subtotal - discount


def create_order(db, payload, user_id):
    """Cria o pedido sem movimentar estoque; a disponibilidade é apenas conferida."""
    if not isinstance(payload, dict):
        raise ValueError("Os dados do pedido são inválidos.")
    lines, subtotal, discount, total = _totals(db, payload)
    client_id = parse_client_id(db, payload.get("client_id"))
    notes = clean_notes(payload.get("notes"))
    code = new_order_code(db)
    cursor = db.execute(
        "INSERT INTO orders(order_code,client_id,user_id,subtotal_cents,discount_cents,"
        "total_cents,notes) VALUES(?,?,?,?,?,?,?)",
        (code, client_id, user_id, subtotal, discount, total, notes),
    )
    order_id = cursor.lastrowid
    db.executemany(
        "INSERT INTO order_items(order_id,product_id,product_name,qty,unit_price_cents,"
        "unit_cost_cents,line_total_cents) VALUES(?,?,?,?,?,?,?)",
        [
            (order_id, product["id"], product["name"], quantity,
             product["price_cents"], product["cost_cents"], line_total)
            for product, quantity, line_total in lines
        ],
    )
    return order_id, code


def pos_draft(db, form):
    """Reexibe o PDV com a cesta digitada quando o pedido é recusado.

    O rascunho não é persistido: serve apenas para o operador corrigir o
    problema sem redigitar produtos, desconto, cliente e observações.
    """
    draft = {
        "id": None,
        "items": [],
        "discount_input": str(form.get("discount", "") or "0").strip() or "0",
        "notes": str(form.get("notes", "") or "")[:MAX_ORDER_NOTES],
        "client_id": None,
    }
    try:
        entries = json.loads(form.get("items", "[]"))
    except (TypeError, json.JSONDecodeError):
        entries = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        try:
            product_id = int(entry.get("id"))
            quantity = int(entry.get("qty"))
        except (TypeError, ValueError):
            continue
        if quantity < 1:
            continue
        product = db.execute(
            "SELECT id,name,stock FROM products WHERE id=?", (product_id,)
        ).fetchone()
        if not product:
            continue
        draft["items"].append({
            "id": product["id"],
            "name": product["name"],
            "qty": quantity,
            "stock": max(0, product["stock"]),
        })
    raw_client = str(form.get("client_id", "") or "").strip()
    if re.fullmatch(r"[1-9]\d{0,9}", raw_client):
        draft["client_id"] = int(raw_client)
    return draft


def pending_checkout(db, order_id):
    return db.execute(
        "SELECT id FROM payment_checkouts WHERE order_id=? AND status='PENDING' "
        "AND COALESCE(expires_at, datetime(created_at, ?)) > datetime('now')",
        (order_id, CHECKOUT_TTL_SQL),
    ).fetchone()


def order_items(db, order_id):
    return [
        dict(item) for item in db.execute(
            "SELECT * FROM order_items WHERE order_id=? ORDER BY id", (order_id,)
        ).fetchall()
    ]


def open_order(db, order_id, user_id=None, seller_only=False):
    """Carrega um pedido aberto e os itens necessários para convertê-lo em venda."""
    order = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not order:
        raise ValueError("Pedido não encontrado.")
    if seller_only and order["user_id"] != user_id:
        raise ValueError("Pedido não encontrado.")
    if order["status"] != "OPEN":
        raise ValueError("Este pedido não está mais aberto.")
    if pending_checkout(db, order_id):
        raise ValueError("Este pedido tem um pagamento online pendente.")
    order = dict(order)
    items = order_items(db, order_id)
    basket = {item["product_id"]: item["qty"] for item in items}
    return order, items, basket


def conversion_lines(db, order, items):
    """Confere o estoque e devolve as linhas com os preços impressos no pedido."""
    lines = []
    subtotal = 0
    for item in items:
        product = db.execute(
            "SELECT * FROM products WHERE id=? AND active=1", (item["product_id"],)
        ).fetchone()
        reserved = reserved_units(db, item["product_id"])
        if not product or product["stock"] - reserved < item["qty"]:
            raise ValueError(
                "Produto do pedido indisponível, insuficiente ou reservado para "
                "pagamento pendente."
            )
        if item["line_total_cents"] != item["unit_price_cents"] * item["qty"]:
            raise ValueError("O pedido está inconsistente. Gere um novo pedido.")
        subtotal += item["line_total_cents"]
        lines.append((
            {
                "id": item["product_id"],
                "name": item["product_name"],
                "price_cents": item["unit_price_cents"],
                "cost_cents": item["unit_cost_cents"],
            },
            item["qty"],
            item["line_total_cents"],
        ))
    if subtotal != order["subtotal_cents"]:
        raise ValueError("O pedido está inconsistente. Gere um novo pedido.")
    if order["total_cents"] != subtotal - order["discount_cents"]:
        raise ValueError("O pedido está inconsistente. Gere um novo pedido.")
    return lines


def require_matching_basket(order, items, payload):
    """Impede converter um pedido diferente do que foi impresso e entregue."""
    raw_items = payload.get("items")
    if isinstance(raw_items, str):
        try:
            raw_items = json.loads(raw_items)
        except (TypeError, json.JSONDecodeError) as error:
            raise ValueError("Os itens da venda são inválidos.") from error
    submitted = sale_basket(raw_items)
    saved = {item["product_id"]: item["qty"] for item in items}
    if submitted != saved:
        raise ValueError(
            "Os itens do pedido foram alterados no PDV. Cancele o pedido e gere outro."
        )
    discount = cents(str(payload.get("discount", 0)))
    if discount != order["discount_cents"]:
        raise ValueError(
            "O desconto do pedido foi alterado no PDV. Cancele o pedido e gere outro."
        )
    raw = str(payload.get("client_id", "") or "").strip()
    if raw and not re.fullmatch(r"[1-9]\d{0,9}", raw):
        raise ValueError("Cliente inválido.")
    client_id = int(raw) if raw else None
    if client_id != order["client_id"]:
        raise ValueError(
            "O cliente do pedido foi alterado no PDV. Cancele o pedido e gere outro."
        )
