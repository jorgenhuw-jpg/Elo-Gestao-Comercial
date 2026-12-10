"""Cadastros da loja e movimentação auditável de estoque."""
import sqlite3
from flask import (Blueprint, current_app, flash, jsonify, redirect, render_template,
                   request, session, url_for)
from .services.cep import CepError, lookup_cep
from .services.clients import format_document, normalize_document, only_digits, save_client
from .services.common import company_required, rows, row
from .services.money import cents
from .services.stock import whole_units
from .db import tenant_db, audit
from .security import rate_limit, require_login, roles_required

catalog_bp = Blueprint("catalog", __name__)

# Nomes de tabela só podem vir desta lista fixa.
_ALLOWED_TABLES = {"products", "suppliers"}


def _table(name):
    if name not in _ALLOWED_TABLES:
        raise ValueError("Cadastro inválido.")
    return name


def _list(table, title, endpoint, inactive_items=None):
    table = _table(table)
    data = rows(f"SELECT * FROM {table} WHERE active=1 ORDER BY name")
    selected = row(f"SELECT * FROM {table} WHERE id=? AND active=1", (request.args.get("edit", "0"),)) if request.args.get("edit", "").isdigit() else None
    return render_template("catalog.html", title=title, endpoint=endpoint, items=data,
                           editing=selected, inactive_items=inactive_items or [])

@catalog_bp.get("/products")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def products():
    inactive = rows("SELECT * FROM products WHERE active=0 ORDER BY name")
    return _list("products", "Produtos e estoque", "catalog.products", inactive)

@catalog_bp.post("/products/save")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def product_save():
    db = tenant_db(); pid = request.form.get("id", "")
    try:
        db.execute("BEGIN IMMEDIATE")
        name = request.form.get("name", "").strip()
        price = cents(request.form.get("price")); cost = cents(request.form.get("cost"))
        qty = whole_units(request.form.get("stock", "0"), "Estoque"); min_qty = whole_units(request.form.get("min_stock", "0"), "Estoque mínimo")
        if not name or qty < 0 or min_qty < 0: raise ValueError("Informe nome e quantidades válidas.")
        if pid:
            old = row("SELECT * FROM products WHERE id=?", (pid,))
            if not old: raise ValueError("Produto não encontrado.")
            delta = qty - old["stock"]
            db.execute("UPDATE products SET sku=?,name=?,category=?,price_cents=?,cost_cents=?,stock=?,min_stock=? WHERE id=?",
                (request.form.get("sku", "").strip() or None, name, request.form.get("category", "").strip(), price, cost, qty, min_qty, pid))
            if delta: db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)", (pid, session["user"]["id"], "AJUSTE", delta, "Ajuste pelo cadastro"))
        else:
            cur = db.execute("INSERT INTO products(sku,name,category,price_cents,cost_cents,stock,min_stock) VALUES(?,?,?,?,?,?,?)",
                (request.form.get("sku", "").strip() or None, name, request.form.get("category", "").strip(), price, cost, qty, min_qty))
            if qty: db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)", (cur.lastrowid, session["user"]["id"], "ENTRADA", qty, "Estoque inicial"))
        db.commit(); audit("PRODUCT_SAVED", name); flash("Produto salvo.", "success")
    except ValueError as e:
        db.rollback(); flash(str(e), "danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao salvar produto.")
        flash("Não foi possível salvar. Confira se o SKU já está cadastrado.", "danger")
    return redirect(url_for("catalog.products"))

@catalog_bp.post("/products/<int:pid>/stock")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def stock_move(pid):
    db = tenant_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        product = row("SELECT * FROM products WHERE id=? AND active=1", (pid,))
        qty = whole_units(request.form.get("qty", "0")); kind = request.form.get("kind")
        if not product or qty <= 0 or kind not in ("ENTRADA", "PERDA", "CONTAGEM"): raise ValueError("Movimentação inválida.")
        if kind == "CONTAGEM":
            delta = qty - product["stock"]; new_stock = qty
        else:
            delta = qty if kind == "ENTRADA" else -qty; new_stock = product["stock"] + delta
        if new_stock < 0: raise ValueError("O estoque não pode ficar negativo.")
        db.execute("UPDATE products SET stock=? WHERE id=?", (new_stock, pid))
        db.execute("INSERT INTO stock_moves(product_id,user_id,kind,qty,note) VALUES(?,?,?,?,?)", (pid, session["user"]["id"], kind, delta, request.form.get("note", "").strip()[:200] or kind))
        db.commit(); audit("STOCK_MOVED", f"produto={pid}; tipo={kind}; quantidade={delta}"); flash("Estoque atualizado.", "success")
    except ValueError as e:
        db.rollback(); flash(str(e), "danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao movimentar estoque.")
        flash("Não foi possível atualizar o estoque. Tente novamente.", "danger")
    return redirect(url_for("catalog.products"))

@catalog_bp.post("/products/<int:pid>/deactivate")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def product_deactivate(pid):
    tenant_db().execute("UPDATE products SET active=0 WHERE id=?", (pid,)); tenant_db().commit()
    flash("Produto desativado. O histórico permanece.", "success"); return redirect(url_for("catalog.products"))

@catalog_bp.post("/products/<int:pid>/activate")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def product_activate(pid):
    db = tenant_db()
    changed = db.execute("UPDATE products SET active=1 WHERE id=? AND active=0", (pid,)).rowcount
    db.commit()
    if changed:
        audit("PRODUCT_ACTIVATED", f"produto={pid}")
        flash("Produto reativado.", "success")
    else:
        flash("Produto inativo não encontrado.", "warning")
    return redirect(url_for("catalog.products"))

def _contact_post(table):
    table = _table(table)
    db = tenant_db(); name = request.form.get("name", "").strip()
    if not name:
        flash("Informe o nome.", "danger"); return
    data = (name, normalize_document(request.form.get("document", "")), request.form.get("phone", "").strip(), request.form.get("email", "").strip())
    cid = request.form.get("id", "")
    if cid: db.execute(f"UPDATE {table} SET name=?,document=?,phone=?,email=? WHERE id=?", (*data, cid))
    else: db.execute(f"INSERT INTO {table}(name,document,phone,email) VALUES(?,?,?,?)", data)
    db.commit(); flash("Cadastro salvo.", "success")

_CLIENT_FORM_FIELDS = (
    "person_type", "name", "trade_name", "document", "phone", "email",
    "zip", "street", "number", "complement", "district", "city", "state",
    "delivery_zip", "delivery_street", "delivery_number", "delivery_complement",
    "delivery_district", "delivery_city", "delivery_state",
    "notes", "marketing_consent",
)


def _escaped_like(value):
    """Trata % e _ como texto, não como curingas do SQL."""
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _client_where(query):
    where = "active=1"
    args = []
    query = (query or "").strip()[:100]
    if query:
        like = _escaped_like(query)
        clauses = [
            f"{field} LIKE ? ESCAPE '\\'"
            for field in ("name", "trade_name", "email", "city", "delivery_city")
        ]
        args = [like] * len(clauses)
        digits = only_digits(query)
        if digits:
            clauses += [
                "document LIKE ? ESCAPE '\\'",
                "REPLACE(REPLACE(REPLACE(REPLACE(phone,'(',''),')',''),'-',''),' ','') "
                "LIKE ? ESCAPE '\\'",
                "REPLACE(zip,'-','') LIKE ? ESCAPE '\\'",
            ]
            args += [f"%{digits}%"] * 3
        where += " AND (" + " OR ".join(clauses) + ")"
    return where, args


def _client_form_values(form):
    values = {field: form.get(field, "") for field in _CLIENT_FORM_FIELDS}
    values["id"] = form.get("id", "")
    values["delivery_same"] = 1 if form.get("delivery_same") in ("1", "on", "true", "yes") else 0
    values["marketing_consent"] = 1 if form.get("marketing_consent") in ("1", "on", "true", "yes") else 0
    return values


def _render_clients(edit_id=None, form_values=None):
    query = request.args.get("q", "").strip()[:100]
    where, args = _client_where(query)
    items = rows(
        f"SELECT * FROM clients WHERE {where} ORDER BY name COLLATE NOCASE",
        tuple(args),
    )
    editing = form_values
    if editing is None and edit_id:
        editing = row("SELECT * FROM clients WHERE id=? AND active=1", (edit_id,))
    inactive = []
    if session["user"]["role"] in ("ADMIN", "LOJA", "ADMIN_LOJA"):
        inactive = rows("SELECT * FROM clients WHERE active=0 ORDER BY name COLLATE NOCASE")
    return render_template(
        "clients.html", items=items, editing=editing, q=query, inactive_items=inactive
    )


@catalog_bp.get("/clients")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def clients():
    edit_id = request.args.get("edit", "")
    return _render_clients(edit_id=int(edit_id) if edit_id.isdigit() else None)


@catalog_bp.post("/clients/save")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def client_save():
    db = tenant_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        client_id = save_client(db, request.form)
        db.commit()
        audit(
            "CLIENT_SAVED",
            f"cliente={client_id}; tipo={request.form.get('person_type', '')}; "
            f"nome={request.form.get('name', '')}",
        )
        flash("Cliente salvo.", "success")
        return redirect(url_for("catalog.clients", edit=client_id))
    except ValueError as error:
        db.rollback()
        flash(str(error), "danger")
        return _render_clients(form_values=_client_form_values(request.form))
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao salvar cliente.")
        flash("Não foi possível salvar o cliente. Tente novamente.", "danger")
        return _render_clients(form_values=_client_form_values(request.form))


@catalog_bp.post("/clients/<int:cid>/deactivate")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def client_deactivate(cid):
    db = tenant_db()
    client = row("SELECT name FROM clients WHERE id=? AND active=1", (cid,))
    if not client:
        flash("Cliente ativo não encontrado.", "warning")
    else:
        db.execute("UPDATE clients SET active=0, updated_at=CURRENT_TIMESTAMP WHERE id=?", (cid,))
        db.commit()
        audit("CLIENT_DEACTIVATED", f"cliente={cid}; nome={client['name']}")
        flash("Cliente desativado. O histórico permanece.", "success")
    return redirect(url_for("catalog.clients"))


@catalog_bp.post("/clients/<int:cid>/activate")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def client_activate(cid):
    db = tenant_db()
    changed = db.execute(
        "UPDATE clients SET active=1, updated_at=CURRENT_TIMESTAMP "
        "WHERE id=? AND active=0", (cid,)
    ).rowcount
    db.commit()
    if changed:
        audit("CLIENT_ACTIVATED", f"cliente={cid}")
        flash("Cliente reativado.", "success")
    else:
        flash("Cliente inativo não encontrado.", "warning")
    return redirect(url_for("catalog.clients"))


@catalog_bp.get("/clients/cep/<cep>")
@require_login
@roles_required("ADMIN", "LOJA", "VENDEDOR")
@company_required
def client_cep(cep):
    # Limita consultas por usuário sem impedir o preenchimento manual.
    if not current_app.config.get("TESTING") and rate_limit(
        f"cep:{session['user']['id']}", 30, 60
    ):
        return jsonify(ok=False, message="Muitas consultas de CEP. Aguarde um instante."), 429
    try:
        address = lookup_cep(cep)
    except CepError as error:
        return jsonify(ok=False, message=str(error)), error.status
    return jsonify(ok=True, **address)

@catalog_bp.get("/suppliers")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def suppliers(): return _list("suppliers", "Fornecedores", "catalog.suppliers")

@catalog_bp.post("/suppliers/save")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def supplier_save():
    _contact_post("suppliers"); return redirect(url_for("catalog.suppliers"))

@catalog_bp.post("/suppliers/<int:pid>/deactivate")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def contact_deactivate(pid):
    db = tenant_db()
    supplier = row("SELECT name FROM suppliers WHERE id=? AND active=1", (pid,))
    if not supplier:
        flash("Fornecedor ativo não encontrado.", "warning")
    else:
        db.execute("UPDATE suppliers SET active=0 WHERE id=?", (pid,))
        db.commit()
        audit("SUPPLIER_DEACTIVATED", f"fornecedor={pid}; nome={supplier['name']}")
        flash("Fornecedor desativado.", "success")
    return redirect(url_for("catalog.suppliers"))
