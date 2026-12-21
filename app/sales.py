"""PDV: preços, totais, descontos, pagamento e baixa de estoque no servidor."""
import json
import re
import sqlite3
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from .db import tenant_db, audit
from .security import require_login, roles_required
from .services.common import company_required, row, rows
from .services.documents import client_profile, company_profile, seller_name
from .services.money import MAX_MONEY_CENTS, cents, fmt
from .services.orders import conversion_lines, open_order, require_matching_basket
from .services.pos import pos_context
from .services.sales import new_receipt_code, reserved_units, sale_basket

sales_bp = Blueprint("sales", __name__, url_prefix="/sales")
PAY_METHODS = {"DINHEIRO", "PIX", "DEBITO", "CREDITO"}


@sales_bp.post("/preview")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def preview():
    """Prévia calculada no servidor; o navegador só envia IDs e quantidades."""
    try:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError("Os dados da venda são inválidos.")
        basket = sale_basket(payload.get("items"))
        subtotal = 0
        items = []
        for pid, qty in basket.items():
            product = row("SELECT id,name,sku,price_cents,stock FROM products WHERE id=? AND active=1", (pid,))
            if not product or product["stock"] < qty:
                raise ValueError("Produto indisponível ou estoque insuficiente.")
            line = product["price_cents"] * qty
            if line > MAX_MONEY_CENTS - subtotal:
                raise ValueError("O total da venda ultrapassa o limite permitido.")
            subtotal += line
            items.append({"id":product["id"],"name":product["name"],"qty":qty,"price":fmt(product["price_cents"]),"line":fmt(line)})
        discount = cents(str(payload.get("discount", 0)))
        if discount > subtotal:
            raise ValueError("Desconto acima do subtotal.")
        return jsonify({"ok":True,"items":items,"subtotal":fmt(subtotal),"total":fmt(subtotal-discount),"total_cents":subtotal-discount})
    except (ValueError, TypeError) as e:
        return jsonify({"ok":False,"error":str(e)}),400

@sales_bp.get("/")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def pos():
    order = None
    raw_order = request.args.get("order", "").strip()
    if raw_order:
        if not re.fullmatch(r"[1-9]\d{0,9}", raw_order):
            flash("Pedido inválido.", "danger")
            return redirect(url_for("sales.pos"))
        order = row(
            "SELECT o.*, c.name AS client_name FROM orders o "
            "LEFT JOIN clients c ON c.id=o.client_id WHERE o.id=?",
            (int(raw_order),),
        )
        if not order:
            flash("Pedido não encontrado.", "danger")
            return redirect(url_for("sales.pos"))
        if session["user"]["role"] == "VENDEDOR" and order["user_id"] != session["user"]["id"]:
            abort(403)
        if order["status"] != "OPEN":
            flash("Este pedido não está mais aberto.", "warning")
            return redirect(url_for("orders.receipt", order_id=order["id"]))
        order_items = rows(
            "SELECT * FROM order_items WHERE order_id=? ORDER BY id", (order["id"],)
        )
        stock_by_product = {
            item["id"]: item for item in rows("SELECT id,stock FROM products")
        }
        order["items"] = [
            {
                "id": item["product_id"],
                "name": item["product_name"],
                "qty": item["qty"],
                "stock": max(0, stock_by_product.get(item["product_id"], {}).get("stock", 0)),
                "price": fmt(item["unit_price_cents"]),
            }
            for item in order_items
        ]
        order["discount_input"] = (
            f"{order['discount_cents'] // 100},{order['discount_cents'] % 100:02d}"
        )
    return render_template(
        "pos.html", order=order, draft=None, fmt=fmt, **pos_context(order)
    )

@sales_bp.post("/complete")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def complete():
    db = tenant_db()
    try:
        raw_order_id = request.form.get("order_id", "").strip()
        if raw_order_id and not re.fullmatch(r"[1-9]\d{0,9}", raw_order_id):
            raise ValueError("Pedido inválido.")
        order_id = int(raw_order_id) if raw_order_id else None
        payload = json.loads(request.form.get("items", "[]"))
        sale_basket(payload)
        db.execute("BEGIN IMMEDIATE")
        current = row("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1")
        if not current: raise ValueError("O caixa foi fechado. Abra um novo turno para vender.")
        order = None
        if order_id:
            order, saved_items, _basket = open_order(
                db, order_id, session["user"]["id"],
                seller_only=session["user"]["role"] == "VENDEDOR",
            )
            require_matching_basket(order, saved_items, request.form)
            lines = conversion_lines(db, order, saved_items)
            subtotal = order["subtotal_cents"]
            discount = order["discount_cents"]
            total = order["total_cents"]
            client_id = order["client_id"]
        else:
            lines=[]; subtotal=0
            for pid, qty in sale_basket(payload).items():
                product = db.execute("SELECT * FROM products WHERE id=? AND active=1", (pid,)).fetchone()
                reserved = reserved_units(db, pid)
                if not product or product["stock"] - reserved < qty:
                    raise ValueError("Produto indisponível, insuficiente ou reservado para pagamento pendente.")
                line_total = product["price_cents"] * qty
                if line_total > MAX_MONEY_CENTS - subtotal:
                    raise ValueError("O total da venda ultrapassa o limite permitido.")
                subtotal += line_total
                lines.append((product, qty, line_total))
            discount = cents(request.form.get("discount", "0"))
            if discount > subtotal: raise ValueError("Desconto não pode superar o subtotal.")
            total=subtotal-discount
            raw_client_id = request.form.get("client_id", "")
            if raw_client_id and not re.fullmatch(r"[1-9]\d{0,9}", raw_client_id):
                raise ValueError("Cliente inválido.")
            client_id = int(raw_client_id) if raw_client_id else None
            if client_id and not row("SELECT id FROM clients WHERE id=? AND active=1", (client_id,)):
                raise ValueError("Cliente não encontrado.")
        methods=request.form.getlist("method[]"); amounts=request.form.getlist("amount[]")
        if not methods or len(methods) != len(amounts) or len(methods) > 20:
            raise ValueError("Confira as formas de pagamento informadas.")
        pays=[]
        for method, amount in zip(methods, amounts):
            val=cents(amount)
            if method not in PAY_METHODS or val <= 0: raise ValueError("Forma de pagamento inválida.")
            pays.append((method,val))
        if not pays: raise ValueError("Informe pelo menos uma forma de pagamento.")
        received=sum(v for _,v in pays); change=0
        if len(pays)==1 and pays[0][0]=="DINHEIRO" and received>=total:
            change=received-total; pays=[("DINHEIRO",total)]
        elif received != total:
            raise ValueError("A soma dos pagamentos precisa ser igual ao total da venda.")
        code=new_receipt_code()
        cur=db.execute("INSERT INTO sales(receipt_code,cash_id,client_id,user_id,subtotal_cents,discount_cents,total_cents,cash_received_cents,change_cents) VALUES(?,?,?,?,?,?,?,?,?)",
            (code,current["id"],client_id,session["user"]["id"],subtotal,discount,total,received if len(methods)==1 and methods[0]=="DINHEIRO" else 0,change))
        sale_id=cur.lastrowid
        for product,qty,line_total in lines:
            db.execute("INSERT INTO sale_items(sale_id,product_id,product_name,qty,unit_price_cents,unit_cost_cents,line_total_cents) VALUES(?,?,?,?,?,?,?)",
                (sale_id,product["id"],product["name"],qty,product["price_cents"],product["cost_cents"],line_total))
            db.execute("UPDATE products SET stock=stock-? WHERE id=?",(qty,product["id"]))
            db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)",(product["id"],session["user"]["id"],"VENDA",-qty,"Venda "+code))
        db.executemany("INSERT INTO payments(sale_id,method,amount_cents) VALUES(?,?,?)",[(sale_id,m,v) for m,v in pays])
        audit_detail = code
        if order_id:
            converted = db.execute(
                "UPDATE orders SET status='CONVERTED',sale_id=?,converted_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND status='OPEN'",
                (sale_id, order_id),
            )
            if converted.rowcount != 1:
                raise ValueError("Este pedido não está mais aberto. Nenhuma venda foi registrada.")
            audit_detail += " · pedido " + order["order_code"]
        db.commit(); audit("SALE_COMPLETED", audit_detail); flash("Venda registrada. Comprovante " + code, "success")
        return redirect(url_for("sales.receipt", sale_id=sale_id))
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
        db.rollback(); flash(str(e) or "Não foi possível concluir a venda.", "danger")
        return redirect(url_for("sales.pos"))
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha no banco ao concluir venda.")
        flash("Não foi possível concluir a venda. Nenhuma alteração foi salva.", "danger")
        return redirect(url_for("sales.pos"))

@sales_bp.get("/history")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def history():
    start=request.args.get("from",""); end=request.args.get("to","")
    query=(
        "SELECT s.*, CASE WHEN s.source='PWA' THEN "
        "COALESCE(NULLIF(s.pwa_cliente_nome,''),'Cliente PWA') "
        "ELSE COALESCE(c.name,'Venda balcão') END AS client_name "
        "FROM sales s LEFT JOIN clients c ON c.id=s.client_id WHERE 1=1"
    ); args=[]
    if start: query += " AND date(s.created_at)>=date(?)"; args.append(start)
    if end: query += " AND date(s.created_at)<=date(?)"; args.append(end)
    query += " ORDER BY s.id DESC LIMIT 250"
    return render_template("history.html", sales=rows(query,args), start=start,end=end,fmt=fmt)

@sales_bp.get("/<int:sale_id>/receipt")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def receipt(sale_id):
    sale=row("SELECT s.*,c.name AS client_name FROM sales s LEFT JOIN clients c ON c.id=s.client_id WHERE s.id=?",(sale_id,))
    if not sale: abort(404)
    if session["user"]["role"] == "VENDEDOR" and sale["user_id"] != session["user"]["id"]:
        abort(403)
    items=rows("SELECT * FROM sale_items WHERE sale_id=?",(sale_id,)); payments=rows("SELECT * FROM payments WHERE sale_id=?",(sale_id,))
    client = row("SELECT * FROM clients WHERE id=?", (sale["client_id"],)) if sale["client_id"] else None
    origin = row("SELECT order_code FROM orders WHERE sale_id=?", (sale_id,))
    if not origin and sale["source"] == "PWA" and sale["pwa_pedido_codigo"]:
        origin = {"order_code": "PWA " + sale["pwa_pedido_codigo"]}
    return render_template(
        "receipt.html", sale=sale, items=items, payments=payments,
        store=company_profile(session["company"]["id"]),
        client=client_profile(client), seller=seller_name(sale["user_id"]),
        origin=origin, fmt=fmt,
    )

@sales_bp.post("/<int:sale_id>/cancel")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def cancel(sale_id):
    db=tenant_db(); db.execute("BEGIN IMMEDIATE")
    sale=row("SELECT * FROM sales WHERE id=? AND status='COMPLETED'",(sale_id,))
    if not sale: db.rollback(); flash("Venda indisponível para cancelamento.","danger"); return redirect(url_for("sales.history"))
    note=request.form.get("note","").strip()
    if not note: db.rollback(); flash("Informe o motivo do cancelamento.","danger"); return redirect(url_for("sales.history"))
    db.execute("UPDATE sales SET status='CANCELLED',cancelled_at=CURRENT_TIMESTAMP,cancelled_by=?,cancel_note=? WHERE id=?",(session["user"]["id"],note[:300],sale_id))
    for item in rows("SELECT * FROM sale_items WHERE sale_id=?",(sale_id,)):
        db.execute("UPDATE products SET stock=stock+? WHERE id=?",(item["qty"],item["product_id"]))
        db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)",(item["product_id"],session["user"]["id"],"ESTORNO",item["qty"],"Cancelamento venda "+sale["receipt_code"]))
    cash_payment=sum(x["amount_cents"] for x in rows("SELECT amount_cents FROM payments WHERE sale_id=? AND method='DINHEIRO'",(sale_id,)))
    if cash_payment and row("SELECT id FROM cash_sessions WHERE id=? AND status='OPEN'",(sale["cash_id"],)):
        db.execute("INSERT INTO cash_moves(cash_id,user_id,kind,amount_cents,note) VALUES(?,?,'SANGRIA',?,?)",(sale["cash_id"],session["user"]["id"],cash_payment,"Estorno em dinheiro da venda "+sale["receipt_code"]))
    db.execute("INSERT INTO financial_entries(kind,category,description,amount_cents,paid_at,user_id) VALUES('SAIDA','Estorno de venda',?,?,date('now','localtime'),?)",
        ("Estorno venda "+sale["receipt_code"],sale["total_cents"],session["user"]["id"]))
    if sale["source"] == "PWA" and sale["origin_pwa_pedido_id"]:
        db.execute(
            "UPDATE pedidos_pwa SET status='CANCELADO', atualizado_em=CURRENT_TIMESTAMP "
            "WHERE id=?", (sale["origin_pwa_pedido_id"],))
    db.commit(); audit("SALE_CANCELLED", sale["receipt_code"]+" · "+note[:200]); flash("Venda cancelada e estoque estornado.","success")
    return redirect(url_for("sales.history"))
