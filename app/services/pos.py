"""Contexto da tela de PDV compartilhado entre a venda e a emissão de pedido."""
from ..db import tenant_db
from .common import row, rows


def pos_context(prefill=None):
    """Produtos, clientes e caixa do PDV, mantendo o que já foi escolhido.

    `prefill` é um pedido carregado ou um rascunho devolvido após erro de
    validação. Nesse caso produtos sem estoque continuam visíveis, porque já
    fazem parte da cesta que o operador está conferindo.
    """
    products = rows(
        "SELECT id,sku,name,price_cents,stock FROM products WHERE active=1 ORDER BY name"
    )
    clients = rows("SELECT id,name,document FROM clients WHERE active=1 ORDER BY name")
    current = row("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1")
    if prefill:
        wanted = {
            int(item["id"]) for item in prefill.get("items") or [] if item.get("id")
        }
        products = [
            product for product in products
            if product["stock"] > 0 or product["id"] in wanted
        ]
        known = {product["id"] for product in products}
        for product_id in sorted(wanted - known):
            product = row(
                "SELECT id,sku,name,price_cents,stock FROM products WHERE id=?",
                (product_id,),
            )
            if product:
                products.append(product)
        client_id = prefill.get("client_id")
        if client_id and not any(client["id"] == client_id for client in clients):
            client = row(
                "SELECT id,name,document FROM clients WHERE id=?", (client_id,)
            )
            if client:
                clients.append(client)
    return {"products": products, "clients": clients, "current": current}
