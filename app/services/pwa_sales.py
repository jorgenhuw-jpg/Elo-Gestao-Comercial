"""Unificação pedido PWA -> venda (sales) para dashboard e histórico.

A venda só é criada quando o pagamento é confirmado manualmente no PDV.
A função é idempotente: um mesmo pedido PWA nunca gera duas vendas.
"""

from ..sales import PAY_METHODS, new_receipt_code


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

    # Entrada financeira da venda PWA (caixa).
    db.execute(
        "INSERT INTO financial_entries(kind,category,description,amount_cents,"
        "paid_at,user_id) VALUES(?,?,?,?,date('now','localtime'),?)",
        (
            "ENTRADA",
            "Venda PWA",
            "Venda PWA " + codigo + " · pedido " + (pedido["codigo"] or str(pedido_id)),
            total,
            user_id,
        ),
    )
    return sale_id, codigo, True


def backfill_pedidos_entregues(db, user_id):
    """Gera vendas para pedidos PWA antigos já entregues e sem venda vinculada.

    Usado para backfill de pedidos que estavam ENTREGUE antes da mudança e foram
    migrados para AGUARDANDO_PAGAMENTO. Considera-os pagos (entrega já feita),
    usando a forma de pagamento prevista no pedido e o caixa aberto atual.
    Retorna a lista de vendas criadas.
    """
    caixas = db.execute(
        "SELECT id FROM cash_sessions WHERE status='OPEN' LIMIT 1"
    ).fetchall()
    if not caixas:
        return []
    cash_id = caixas[0]["id"]

    pedidos = db.execute(
        "SELECT id FROM pedidos_pwa "
        "WHERE status='AGUARDANDO_PAGAMENTO' "
        "AND id NOT IN (SELECT origin_pwa_pedido_id FROM sales WHERE source='PWA' "
        "AND origin_pwa_pedido_id IS NOT NULL) "
        "ORDER BY criado_em ASC"
    ).fetchall()

    criadas = []
    for pedido in pedidos:
        pedido_id = pedido["id"]
        pedido_row = db.execute(
            "SELECT * FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        metodo = (pedido_row["forma_pagamento_prevista"] or "PIX").strip().upper()
        if metodo not in PAY_METHODS:
            metodo = "PIX"
        try:
            venda_id, codigo, criada = create_sale_from_pwa_pedido(
                db, pedido_id, cash_id, user_id, metodo
            )
            if criada:
                db.execute(
                    "UPDATE pedidos_pwa SET status='PAGAMENTO_CONFIRMADO', "
                    "atualizado_em=CURRENT_TIMESTAMP WHERE id=?",
                    (pedido_id,),
                )
                criadas.append({
                    "pedido_id": pedido_id,
                    "pedido_codigo": pedido_row["codigo"],
                    "venda_id": venda_id,
                    "receipt_code": codigo,
                    "metodo": metodo,
                })
        except ValueError:
            # Pula pedidos que não podem ser convertidos (estoque insuficiente etc.)
            continue
    return criadas
