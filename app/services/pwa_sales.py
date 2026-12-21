"""Unificação pedido PWA -> venda (sales) para dashboard e histórico.

A venda só é criada quando o pagamento é confirmado manualmente no PDV.
A função é idempotente: um mesmo pedido PWA nunca gera duas vendas.
"""

from .sales import new_receipt_code


def find_sale_for_pedido(db, pedido_id):
    """Retorna a venda já vinculada ao pedido PWA, se existir."""
    return db.execute(
        "SELECT id, receipt_code FROM sales WHERE origin_pwa_pedido_id=? LIMIT 1",
        (pedido_id,),
    ).fetchone()


def create_sale_from_pwa_pedido(db, pedido_id, cash_id, user_id, method):
    """Cria venda COMPLETED para um pedido PWA pago.

    Deve ser chamada dentro de uma transação aberta pelo chamador.
    Retorna (sale_id, receipt_code, criada_agora).
    """
    existente = find_sale_for_pedido(db, pedido_id)
    if existente:
        return existente["id"], existente["receipt_code"], False

    pedido = db.execute(
        "SELECT * FROM pedidos_pwa WHERE id=?", (pedido_id,)
    ).fetchone()
    if not pedido:
        raise ValueError("Pedido online não encontrado.")

    itens = db.execute(
        "SELECT * FROM itens_pedido_pwa WHERE pedido_id=? ORDER BY id",
        (pedido_id,),
    ).fetchall()
    if not itens:
        raise ValueError("Pedido online sem itens.")

    produtos = {}
    for item in itens:
        produto = db.execute(
            "SELECT id, name, price_cents, cost_cents, stock FROM products WHERE id=?",
            (item["produto_id"],),
        ).fetchone()
        if not produto:
            raise ValueError(f"Produto {item['produto_nome']} não está mais cadastrado.")
        if produto["stock"] < item["qty"]:
            raise ValueError(
                f"Estoque insuficiente para {produto['name']} "
                f"(disponível: {produto['stock']}, pedido: {item['qty']})."
            )
        produtos[item["id"]] = produto

    subtotal = sum(int(item["linha_total_cents"]) for item in itens)
    total = int(pedido["total_cents"])
    if total > subtotal:
        raise ValueError("O total do pedido é maior que a soma dos itens.")
    desconto = subtotal - total

    codigo = new_receipt_code()
    cur = db.execute(
        "INSERT INTO sales(receipt_code,cash_id,client_id,user_id,subtotal_cents,"
        "discount_cents,total_cents,source,origin_pwa_pedido_id,pwa_pedido_codigo,"
        "pwa_cliente_nome,pwa_cliente_telefone,pwa_tipo_consumo,pwa_forma_pagamento) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            codigo,
            cash_id,
            None,
            user_id,
            subtotal,
            desconto,
            total,
            "PWA",
            pedido_id,
            pedido["codigo"] or "",
            pedido["cliente_nome"] or "",
            pedido["cliente_telefone"] or "",
            pedido["tipo_consumo"] or "ENTREGA",
            method,
        ),
    )
    sale_id = cur.lastrowid

    for item in itens:
        produto = produtos[item["id"]]
        preco = int(item["preco_unitario_cents"])
        linha = int(item["linha_total_cents"])
        db.execute(
            "INSERT INTO sale_items(sale_id,product_id,product_name,qty,"
            "unit_price_cents,unit_cost_cents,line_total_cents) VALUES(?,?,?,?,?,?,?)",
            (
                sale_id,
                item["produto_id"],
                item["produto_nome"],
                item["qty"],
                preco,
                produto["cost_cents"],
                linha,
            ),
        )
        db.execute(
            "UPDATE products SET stock=stock-? WHERE id=?",
            (item["qty"], item["produto_id"]),
        )
        db.execute(
            "INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)",
            (
                item["produto_id"],
                user_id,
                "VENDA",
                -int(item["qty"]),
                "Venda PWA " + codigo + " · pedido " + (pedido["codigo"] or str(pedido_id)),
            ),
        )

    db.execute(
        "INSERT INTO payments(sale_id,method,amount_cents) VALUES(?,?,?)",
        (sale_id, method, total),
    )
    return sale_id, codigo, True
