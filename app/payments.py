"""Company-scoped hosted payments and verified provider notifications."""
import hashlib
import json
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from .db import _connect, audit, master_db, tenant_db, tenant_path, write_audit
from .security import require_login, roles_required
from .services.common import company_required, row, rows
from .services.checkouts import expire_stale_checkouts, expiration_timestamp, is_expired
from .services.money import cents
from .services.orders import conversion_lines, open_order, require_matching_basket
from .services.payment_gateways import (
    GatewayError, PROVIDERS, create_checkout, decrypt_credentials, encrypt_credentials,
    fetch_payment, is_approved, is_rejected, verify_webhook,
)
from .services.sales import new_receipt_code, reserved_units, sale_basket

payments_bp = Blueprint("payments", __name__, url_prefix="/payments")


def _company_db_key(company_id):
    return master_db().execute(
        "SELECT db_key FROM companies WHERE id=? AND active=1", (company_id,)
    ).fetchone()


def _provider_config(db, provider):
    item = db.execute(
        "SELECT credentials_ciphertext,enabled FROM payment_provider_configs WHERE provider=?",
        (provider,),
    ).fetchone()
    if not item or not item["enabled"]:
        raise GatewayError("Este provedor não está configurado e ativo para a empresa.")
    return decrypt_credentials(item["credentials_ciphertext"])


def _safe_checkout_url(value, provider):
    if not isinstance(value, str):
        return ""
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return ""
    allowed = {
        "MERCADO_PAGO": ("mercadopago.com", "mercadolibre.com"),
        "PAGBANK": ("pagseguro.com", "pagseguro.uol.com.br", "pagbank.com.br"),
        "ASAAS": ("asaas.com",),
        "STRIPE": ("stripe.com",),
        "PAGARME": ("pagar.me",),
    }.get(provider, ())
    if not any(parsed.hostname == host or parsed.hostname.endswith("." + host) for host in allowed):
        return ""
    return value


@payments_bp.route("/settings", methods=["GET", "POST"])
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def settings():
    db = tenant_db()
    if request.method == "POST":
        provider = request.form.get("provider", "").upper()
        if provider not in PROVIDERS:
            abort(400)
        try:
            existing = db.execute(
                "SELECT credentials_ciphertext FROM payment_provider_configs WHERE provider=?", (provider,)
            ).fetchone()
            credentials = decrypt_credentials(existing["credentials_ciphertext"]) if existing else {}
            for name in PROVIDERS[provider]["fields"]:
                supplied = request.form.get(name, "").strip()
                if name == "environment":
                    if supplied not in {"sandbox", "production"}:
                        raise GatewayError("Escolha um ambiente válido.")
                    credentials[name] = supplied
                elif supplied:
                    if len(supplied) > 500:
                        raise GatewayError("Uma das credenciais ultrapassa o limite permitido.")
                    credentials[name] = supplied
                elif name not in credentials:
                    raise GatewayError("Preencha todas as credenciais obrigatórias deste provedor.")
            enabled = 1 if request.form.get("enabled") == "1" else 0
            ciphertext = encrypt_credentials(credentials)
            db.execute(
                "INSERT INTO payment_provider_configs(provider,credentials_ciphertext,enabled) VALUES(?,?,?) "
                "ON CONFLICT(provider) DO UPDATE SET credentials_ciphertext=excluded.credentials_ciphertext, "
                "enabled=excluded.enabled,updated_at=CURRENT_TIMESTAMP",
                (provider, ciphertext, enabled),
            )
            db.commit()
            audit("PAYMENT_PROVIDER_CONFIGURED", provider + (" enabled" if enabled else " disabled"))
            flash("Configuração de pagamentos atualizada.", "success")
        except GatewayError as exc:
            db.rollback()
            flash(str(exc), "danger")
        return redirect(url_for("payments.settings"))

    configured = {}
    for item in rows("SELECT provider,enabled,credentials_ciphertext FROM payment_provider_configs"):
        try:
            stored = decrypt_credentials(item["credentials_ciphertext"])
        except GatewayError:
            stored = {}
        configured[item["provider"]] = {
            "enabled": bool(item["enabled"]),
            "environment": stored.get("environment", "production"),
        }
    return render_template("payment_settings.html", providers=PROVIDERS,
                           configured=configured,
                           encryption_ready=bool(current_app.config.get("PAYMENT_ENCRYPTION_KEY")))


@payments_bp.get("/providers")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def provider_list():
    enabled = rows("SELECT provider FROM payment_provider_configs WHERE enabled=1 ORDER BY provider")
    return jsonify({"providers": [item["provider"] for item in enabled]})


@payments_bp.get("/pending")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def pending():
    db = tenant_db()
    expired = expire_stale_checkouts(db)
    if expired:
        audit("PAYMENT_CHECKOUTS_EXPIRED", f"{expired} checkout(s) sem pagamento liberaram as reservas.")
    payments = rows(
        "SELECT id,provider,method,amount_cents,external_reference,created_at,expires_at,checkout_url "
        "FROM payment_checkouts WHERE status='PENDING' ORDER BY id DESC LIMIT 100"
    )
    return render_template("payment_pending.html", payments=payments)


def _snapshot_sale(db, form):
    raw_order_id = str(form.get("order_id", "") or "").strip()
    if raw_order_id and not re.fullmatch(r"[1-9]\d{0,9}", raw_order_id):
        raise ValueError("Pedido inválido.")
    order_id = int(raw_order_id) if raw_order_id else None

    current = db.execute("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1").fetchone()
    if not current:
        raise ValueError("Abra o caixa antes de registrar vendas.")

    order = None
    if order_id:
        order, saved_items, _basket = open_order(
            db, order_id, session["user"]["id"],
            seller_only=session["user"]["role"] == "VENDEDOR",
        )
        require_matching_basket(order, saved_items, form)
        lines = conversion_lines(db, order, saved_items)
        subtotal = order["subtotal_cents"]
        discount = order["discount_cents"]
        total = order["total_cents"]
        client_id = order["client_id"]
        if total <= 0:
            raise ValueError("O total do pedido deve ser maior que zero para pagamento online.")
        return current, lines, subtotal, discount, total, client_id, order

    try:
        basket_items = json.loads(form.get("items", "[]"))
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Os itens da venda são inválidos.") from exc
    basket = sale_basket(basket_items)

    lines = []
    subtotal = 0
    for product_id, quantity in basket.items():
        product = db.execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
        reserved = reserved_units(db, product_id)
        if not product or product["stock"] - reserved < quantity:
            raise ValueError("Produto indisponível ou estoque reservado para outro pagamento.")
        line_total = product["price_cents"] * quantity
        subtotal += line_total
        lines.append((product, quantity, line_total))
    discount = cents(form.get("discount", "0"))
    if discount > subtotal:
        raise ValueError("Desconto não pode superar o subtotal.")
    total = subtotal - discount
    if total <= 0:
        raise ValueError("O total deve ser maior que zero para pagamento online.")
    raw_client_id = form.get("client_id", "")
    if raw_client_id and not re.fullmatch(r"[1-9]\d{0,9}", raw_client_id):
        raise ValueError("Cliente inválido.")
    client_id = int(raw_client_id) if raw_client_id else None
    if client_id and not db.execute("SELECT id FROM clients WHERE id=? AND active=1", (client_id,)).fetchone():
        raise ValueError("Cliente não encontrado.")
    return current, lines, subtotal, discount, total, client_id, None


@payments_bp.post("/checkout")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def checkout():
    db = tenant_db()
    provider = request.form.get("provider", "").upper()
    method = request.form.get("gateway_method", "").upper()
    if provider not in PROVIDERS or method not in {"PIX", "CREDITO"}:
        flash("Escolha um provedor e Pix ou cartão à vista.", "danger")
        return redirect(url_for("sales.pos"))
    try:
        credentials = _provider_config(db, provider)
        expire_stale_checkouts(db)
        db.execute("BEGIN IMMEDIATE")
        current, lines, subtotal, discount, total, client_id, order = _snapshot_sale(db, request.form)
        reference = secrets.token_urlsafe(24)
        cursor = db.execute(
            "INSERT INTO payment_checkouts(provider,external_reference,status,method,amount_cents,cash_id,client_id,"
            "user_id,subtotal_cents,discount_cents,order_id,expires_at) "
            "VALUES(?,?,'PENDING',?,?,?,?,?,?,?,?,?)",
            (provider, reference, method, total, current["id"], client_id, session["user"]["id"],
             subtotal, discount, order["id"] if order else None, expiration_timestamp()),
        )
        checkout_id = cursor.lastrowid
        db.executemany(
            "INSERT INTO payment_checkout_items(checkout_id,product_id,product_name,qty,unit_price_cents,unit_cost_cents,line_total_cents) "
            "VALUES(?,?,?,?,?,?,?)",
            [(checkout_id, product["id"], product["name"], qty, product["price_cents"], product["cost_cents"], line)
             for product, qty, line in lines],
        )
        db.commit()
        callback_url = url_for("payments.webhook", provider=provider.lower(),
                               company_id=session["company"]["id"], _external=True)
        return_url = url_for("payments.checkout_status", checkout_id=checkout_id, _external=True)
        created = create_checkout(provider, credentials, reference, total, method,
                                  ("Pedido " + order["order_code"]) if order
                                  else ("Venda Plift Sys " + reference[-8:]),
                                  callback_url, return_url)
        safe_url = _safe_checkout_url(created.get("url"), provider)
        if not created.get("external_id") or not safe_url:
            raise GatewayError("O provedor não retornou um link de pagamento seguro.")
        db.execute(
            "UPDATE payment_checkouts SET external_payment_id=?,checkout_url=?,pix_copy_paste=?,updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='PENDING'",
            (created["external_id"], safe_url, created.get("pix", ""), checkout_id),
        )
        db.commit()
        audit("PAYMENT_CHECKOUT_CREATED",
              provider + " " + reference + (" · pedido " + order["order_code"] if order else ""))
        return redirect(url_for("payments.checkout_status", checkout_id=checkout_id))
    except (ValueError, GatewayError, KeyError, TypeError, sqlite3.Error) as exc:
        db.rollback()
        if "checkout_id" in locals():
            db.execute("UPDATE payment_checkouts SET status='ERROR',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status='PENDING'", (checkout_id,))
            db.commit()
        current_app.logger.warning("Não foi possível criar checkout (%s).", type(exc).__name__)
        flash(str(exc) if isinstance(exc, ValueError) else "Não foi possível iniciar o pagamento. Verifique as configurações do provedor.", "danger")
        return redirect(url_for("sales.pos"))


@payments_bp.get("/checkout/<int:checkout_id>")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def checkout_status(checkout_id):
    db = tenant_db()
    expire_stale_checkouts(db)
    payment = row("SELECT * FROM payment_checkouts WHERE id=?", (checkout_id,))
    if not payment:
        abort(404)
    if session["user"]["role"] == "VENDEDOR" and payment["user_id"] != session["user"]["id"]:
        abort(403)
    return render_template("payment_checkout.html", payment=payment)


def _apply_remote_status(db, checkout, remote, company_id=None, transaction_open=False):
    if not remote or remote.get("reference") != checkout["external_reference"]:
        raise GatewayError("A referência do pagamento não corresponde a esta venda.")
    if remote.get("amount_cents") != checkout["amount_cents"]:
        raise GatewayError("O valor confirmado pelo provedor não corresponde à venda.")
    provider = checkout["provider"]
    status = remote.get("status")
    if not is_approved(provider, status) and not is_rejected(provider, status):
        return "PENDING"
    next_status = "APPROVED" if is_approved(provider, status) else "REJECTED"
    if not transaction_open:
        db.execute("BEGIN IMMEDIATE")
    fresh = db.execute("SELECT * FROM payment_checkouts WHERE id=?", (checkout["id"],)).fetchone()
    if not fresh:
        if not transaction_open:
            db.commit()
        return "MISSING"
    if fresh["status"] == "APPROVED":
        if not transaction_open:
            db.commit()
        return "APPROVED"
    if next_status == "REJECTED":
        if fresh["status"] == "PENDING":
            db.execute("UPDATE payment_checkouts SET status='REJECTED',updated_at=CURRENT_TIMESTAMP WHERE id=?", (checkout["id"],))
            result = "REJECTED"
        else:
            result = fresh["status"]
        if not transaction_open:
            db.commit()
        return result

    # O provedor confirmou o pagamento, mas a reserva local já venceu (ou o
    # checkout foi encerrado). Criar a venda agora poderia consumir estoque
    # reservado a outra operação; registra para conciliação manual.
    if fresh["status"] != "PENDING" or is_expired(fresh["expires_at"]):
        if fresh["status"] != "ERROR":
            db.execute("UPDATE payment_checkouts SET status='ERROR',updated_at=CURRENT_TIMESTAMP WHERE id=?", (checkout["id"],))
        if not transaction_open:
            db.commit()
        write_audit(
            fresh["user_id"],
            company_id or session.get("company", {}).get("id", 0),
            "PAYMENT_LATE_APPROVAL",
            "Pagamento aprovado após a expiração; conciliação manual. " + checkout["external_reference"],
        )
        return "ERROR"

    db.execute("UPDATE payment_checkouts SET status='APPROVED',updated_at=CURRENT_TIMESTAMP WHERE id=?", (checkout["id"],))
    current = db.execute("SELECT * FROM cash_sessions WHERE id=? AND status='OPEN'", (fresh["cash_id"],)).fetchone()
    if not current:
        db.rollback()
        raise GatewayError("O caixa original foi fechado; pagamento aprovado exige conciliação manual.")
    items = db.execute("SELECT * FROM payment_checkout_items WHERE checkout_id=?", (checkout["id"],)).fetchall()
    for item in items:
        product = db.execute("SELECT stock,active FROM products WHERE id=?", (item["product_id"],)).fetchone()
        if not product or not product["active"] or product["stock"] < item["qty"]:
            db.rollback()
            raise GatewayError("O estoque da venda aprovada não está disponível; conciliação manual necessária.")
    order = None
    if fresh["order_id"]:
        order = db.execute(
            "SELECT * FROM orders WHERE id=? AND status='OPEN'", (fresh["order_id"],)
        ).fetchone()
        saved_items = db.execute(
            "SELECT product_id,qty,unit_price_cents FROM order_items WHERE order_id=?",
            (fresh["order_id"],),
        ).fetchall()
        checkout_items = sorted(
            (item["product_id"], item["qty"], item["unit_price_cents"]) for item in items
        )
        order_items = sorted(
            (item["product_id"], item["qty"], item["unit_price_cents"]) for item in saved_items
        )
        if (not order or checkout_items != order_items
                or fresh["subtotal_cents"] != order["subtotal_cents"]
                or fresh["discount_cents"] != order["discount_cents"]
                or fresh["amount_cents"] != order["total_cents"]):
            db.rollback()
            raise GatewayError(
                "O pedido do pagamento foi cancelado, alterado ou já convertido; "
                "conciliação manual necessária."
            )
    receipt_code = new_receipt_code()
    sale = db.execute(
        "INSERT INTO sales(receipt_code,cash_id,client_id,user_id,subtotal_cents,discount_cents,total_cents) "
        "VALUES(?,?,?,?,?,?,?)",
        (receipt_code, fresh["cash_id"], fresh["client_id"], fresh["user_id"],
         fresh["subtotal_cents"], fresh["discount_cents"], fresh["amount_cents"]),
    )
    sale_id = sale.lastrowid
    for item in items:
        db.execute(
            "INSERT INTO sale_items(sale_id,product_id,product_name,qty,unit_price_cents,unit_cost_cents,line_total_cents) "
            "VALUES(?,?,?,?,?,?,?)",
            (sale_id, item["product_id"], item["product_name"], item["qty"],
             item["unit_price_cents"], item["unit_cost_cents"], item["line_total_cents"]),
        )
        db.execute("UPDATE products SET stock=stock-? WHERE id=?", (item["qty"], item["product_id"]))
        db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)",
                   (item["product_id"], fresh["user_id"], "VENDA", -item["qty"], "Venda " + receipt_code))
    db.execute("INSERT INTO payments(sale_id,method,amount_cents,provider,external_payment_id,status) VALUES(?,?,?,?,?,'APPROVED')",
               (sale_id, fresh["method"], fresh["amount_cents"], provider, remote.get("id")))
    db.execute("UPDATE payment_checkouts SET sale_id=?,external_payment_id=COALESCE(?,external_payment_id) WHERE id=?",
               (sale_id, remote.get("id"), checkout["id"]))
    if order:
        converted = db.execute(
            "UPDATE orders SET status='CONVERTED',sale_id=?,converted_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status='OPEN'",
            (sale_id, order["id"]),
        )
        if converted.rowcount != 1:
            db.rollback()
            raise GatewayError(
                "O pedido foi alterado durante a confirmação do pagamento; "
                "conciliação manual necessária."
            )
    db.commit()
    write_audit(fresh["user_id"], company_id or session.get("company", {}).get("id", 0),
                "SALE_COMPLETED",
                receipt_code + (" · pedido " + order["order_code"] if order else ""))
    return "APPROVED"


@payments_bp.post("/checkout/<int:checkout_id>/refresh")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def refresh_checkout(checkout_id):
    db = tenant_db()
    expire_stale_checkouts(db)
    payment = db.execute("SELECT * FROM payment_checkouts WHERE id=?", (checkout_id,)).fetchone()
    if not payment:
        abort(404)
    if session["user"]["role"] == "VENDEDOR" and payment["user_id"] != session["user"]["id"]:
        abort(403)
    if payment["status"] == "PENDING" and payment["external_payment_id"]:
        try:
            credentials = _provider_config(db, payment["provider"])
            remote = fetch_payment(payment["provider"], credentials, payment["external_payment_id"])
            result = _apply_remote_status(db, payment, remote)
            if result == "ERROR":
                flash(
                    "O provedor confirmou o pagamento depois da expiração. "
                    "A venda não foi convertida; faça a conciliação manual.",
                    "warning",
                )
        except GatewayError as exc:
            flash(str(exc), "warning")
    return redirect(url_for("payments.checkout_status", checkout_id=checkout_id))


def _event_data(provider, event):
    if provider == "MERCADO_PAGO":
        return str(event.get("data", {}).get("id") or event.get("id") or ""), str(event.get("id") or "" )
    if provider == "PAGBANK":
        charges = event.get("charges") or []
        charge = charges[0] if charges else event
        return str(charge.get("id", "")), str(event.get("id") or charge.get("id") or "")
    if provider == "ASAAS":
        payment = event.get("payment", {})
        return str(payment.get("id", "")), str(event.get("id") or "")
    if provider == "STRIPE":
        obj = event.get("data", {}).get("object", {})
        return str(obj.get("id", "")), str(event.get("id") or "")
    obj = event.get("data", event)
    return str(obj.get("id", "")), str(event.get("id") or obj.get("id") or "")


@payments_bp.post("/webhook/<int:company_id>/<provider>")
def webhook(company_id, provider):
    provider = provider.upper()
    if provider not in PROVIDERS:
        abort(404)
    company = _company_db_key(company_id)
    if not company:
        abort(404)
    path = tenant_path(company["db_key"])
    db = _connect(path)
    raw_body = request.get_data(cache=True)
    try:
        config = db.execute(
            "SELECT credentials_ciphertext,enabled FROM payment_provider_configs WHERE provider=?", (provider,)
        ).fetchone()
        if not config or not config["enabled"]:
            abort(404)
        credentials = decrypt_credentials(config["credentials_ciphertext"])
        if not verify_webhook(provider, credentials, raw_body, request.headers, request.args):
            abort(401)
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            abort(400)
        external_id, event_id = _event_data(provider, event)
        if not external_id:
            abort(400)
        event_id = event_id or hashlib.sha256(raw_body).hexdigest()
        expire_stale_checkouts(db)
        remote = fetch_payment(provider, credentials, external_id)
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("INSERT INTO payment_webhook_events(provider,event_id) VALUES(?,?)", (provider, event_id))
        except sqlite3.IntegrityError:
            db.rollback()
            return jsonify({"ok": True, "duplicate": True})
        checkout = db.execute(
            "SELECT * FROM payment_checkouts WHERE provider=? AND external_reference=?",
            (provider, remote.get("reference")),
        ).fetchone()
        if not checkout:
            checkout = db.execute(
                "SELECT * FROM payment_checkouts WHERE provider=? AND external_payment_id=?",
                (provider, external_id),
            ).fetchone()
        if not checkout:
            db.rollback()
            abort(409, "Pagamento externo sem checkout correspondente.")
        _apply_remote_status(db, checkout, remote, company_id=company_id, transaction_open=True)
        db.execute("UPDATE payment_webhook_events SET checkout_id=? WHERE provider=? AND event_id=?",
                   (checkout["id"], provider, event_id))
        db.commit()
        return jsonify({"ok": True})
    finally:
        db.close()
