"""Pedidos impressos antes do pagamento: emissão, reimpressão e cancelamento."""
import json
import sqlite3

from flask import (
    Blueprint, abort, current_app, flash, jsonify, redirect, render_template,
    request, session, url_for,
)

from .db import audit, tenant_db
from .security import require_login, roles_required
from .services.common import company_required, row, rows
from .services.documents import client_profile, company_profile, seller_name, seller_names
from .services.money import fmt
from .services.orders import create_order, order_items, pending_checkout, pos_draft
from .services.pos import pos_context

orders_bp = Blueprint("orders", __name__, url_prefix="/orders")


def _form_payload(form):
    """Converte o formulário do PDV para o mesmo formato aceito pelo JSON."""
    try:
        items = json.loads(form.get("items", "[]"))
    except (TypeError, json.JSONDecodeError):
        items = None
    return {
        "items": items,
        "discount": form.get("discount", 0),
        "client_id": form.get("client_id", ""),
        "notes": form.get("notes", ""),
    }


def _visible_order(order_id):
    order = row(
        "SELECT o.*, c.name AS client_name FROM orders o "
        "LEFT JOIN clients c ON c.id=o.client_id WHERE o.id=?",
        (order_id,),
    )
    if not order:
        abort(404)
    if session["user"]["role"] == "VENDEDOR" and order["user_id"] != session["user"]["id"]:
        abort(403)
    return order


@orders_bp.get("/")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def index():
    status = request.args.get("status", "").upper()
    if status not in {"", "OPEN", "CONVERTED", "CANCELLED"}:
        status = ""
    conditions = []
    args = []
    if session["user"]["role"] == "VENDEDOR":
        conditions.append("o.user_id=?")
        args.append(session["user"]["id"])
    if status:
        conditions.append("o.status=?")
        args.append(status)
    query = (
        "SELECT o.*, c.name AS client_name FROM orders o "
        "LEFT JOIN clients c ON c.id=o.client_id"
    )
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY o.id DESC LIMIT 250"
    items = rows(query, args)
    names = seller_names([item["user_id"] for item in items])
    for item in items:
        item["seller_name"] = names.get(item["user_id"], "")
    return render_template("orders.html", orders=items, status=status, fmt=fmt)


@orders_bp.post("/new")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def new():
    db = tenant_db()
    wants_html = not request.is_json
    if wants_html:
        payload = _form_payload(request.form)
    else:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({"ok": False, "error": "Os dados do pedido são inválidos."}), 400
    try:
        db.execute("BEGIN IMMEDIATE")
        order_id, code = create_order(db, payload, session["user"]["id"])
        db.commit()
        audit("ORDER_CREATED", code)
        if wants_html:
            flash(
                f"Pedido {code} gerado. Confira a impressão e finalize a venda "
                "quando o pagamento for confirmado.",
                "success",
            )
            return redirect(
                url_for("orders.receipt", order_id=order_id, print=1), code=303
            )
        return jsonify({
            "ok": True,
            "id": order_id,
            "code": code,
            "redirect": url_for("orders.receipt", order_id=order_id, print=1),
        })
    except (ValueError, TypeError, KeyError) as error:
        db.rollback()
        message = str(error) or "Não foi possível gerar o pedido."
        if not wants_html:
            return jsonify({"ok": False, "error": message}), 400
        # O formulário volta preenchido; nada foi gravado no banco.
        draft = pos_draft(db, request.form)
        current_app.logger.info("Pedido recusado: %s", message)
        flash(message, "danger")
        return render_template(
            "pos.html", order=None, draft=draft, fmt=fmt, **pos_context(draft)
        )
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha no banco ao gerar pedido.")
        message = "Não foi possível gerar o pedido. Nenhuma alteração foi salva."
        if not wants_html:
            return jsonify({"ok": False, "error": message}), 500
        draft = pos_draft(db, request.form)
        flash(message, "danger")
        return render_template(
            "pos.html", order=None, draft=draft, fmt=fmt, **pos_context(draft)
        )


@orders_bp.get("/<int:order_id>")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def receipt(order_id):
    order = _visible_order(order_id)
    client = None
    if order["client_id"]:
        client = row("SELECT * FROM clients WHERE id=?", (order["client_id"],))
    return render_template(
        "order.html",
        order=order,
        items=order_items(tenant_db(), order_id),
        store=company_profile(session["company"]["id"]),
        client=client_profile(client),
        seller=seller_name(order["user_id"]),
        fmt=fmt,
    )


@orders_bp.post("/<int:order_id>/cancel")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def cancel(order_id):
    db = tenant_db()
    note = request.form.get("note", "").strip()
    target = url_for("orders.receipt", order_id=order_id)
    if not note:
        flash("Informe o motivo do cancelamento do pedido.", "danger")
        return redirect(target)
    db.execute("BEGIN IMMEDIATE")
    try:
        order = db.execute(
            "SELECT * FROM orders WHERE id=? AND status='OPEN'", (order_id,)
        ).fetchone()
        if not order:
            raise ValueError("Pedido indisponível para cancelamento.")
        if pending_checkout(db, order_id):
            raise ValueError(
                "Este pedido tem um pagamento online pendente. Aguarde a "
                "confirmação ou o estorno antes de cancelar."
            )
        cursor = db.execute(
            "UPDATE orders SET status='CANCELLED',cancelled_at=CURRENT_TIMESTAMP,"
            "cancelled_by=?,cancel_note=? WHERE id=? AND status='OPEN'",
            (session["user"]["id"], note[:300], order_id),
        )
        if cursor.rowcount != 1:
            raise ValueError("Pedido indisponível para cancelamento.")
        db.commit()
        audit("ORDER_CANCELLED", order["order_code"] + " · " + note[:200])
        flash("Pedido cancelado. Nenhum estoque foi movimentado.", "success")
    except ValueError as error:
        db.rollback()
        flash(str(error), "danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha no banco ao cancelar pedido.")
        flash("Não foi possível cancelar o pedido. Tente novamente.", "danger")
    return redirect(target)
