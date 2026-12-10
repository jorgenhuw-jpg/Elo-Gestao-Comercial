"""Operações de caixa sempre associadas ao turno aberto."""
import sqlite3
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from .db import tenant_db, audit
from .services.common import company_required, row, rows
from .services.checkouts import expire_stale_checkouts
from .services.money import cents, fmt
from .security import require_login, roles_required

cash_bp = Blueprint("cash", __name__, url_prefix="/cash")

@cash_bp.get("/")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def index():
    current = row("SELECT * FROM cash_sessions WHERE status='OPEN' ORDER BY id DESC LIMIT 1")
    history = rows("SELECT * FROM cash_sessions ORDER BY id DESC LIMIT 20")
    movements = rows("SELECT * FROM cash_moves ORDER BY id DESC LIMIT 15")
    return render_template("cash.html", current=current, history=history, movements=movements)

@cash_bp.post("/open")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def open_cash():
    db = tenant_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        if row("SELECT id FROM cash_sessions WHERE status='OPEN' LIMIT 1"):
            db.rollback()
            flash("Já existe um caixa aberto.", "warning")
        else:
            db.execute("INSERT INTO cash_sessions(opened_by,opening_cents) VALUES(?,?)", (session["user"]["id"], cents(request.form.get("opening", "0"))))
            db.commit(); audit("CASH_OPENED", "fundo="+str(request.form.get("opening","0"))); flash("Caixa aberto.", "success")
    except ValueError as e:
        db.rollback(); flash(str(e), "danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao abrir caixa.")
        flash("Não foi possível abrir o caixa. Tente novamente.", "danger")
    return redirect(url_for("cash.index"))

@cash_bp.post("/move")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def move():
    db = tenant_db(); current = row("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1")
    try:
        db.execute("BEGIN IMMEDIATE")
        current = row("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1")
        kind = request.form.get("kind"); amount = cents(request.form.get("amount", "0"))
        if not current or kind not in ("SUPRIMENTO", "SANGRIA") or amount <= 0:
            raise ValueError("Confira se o caixa está aberto e informe uma movimentação válida.")
        db.execute("INSERT INTO cash_moves(cash_id,user_id,kind,amount_cents,note) VALUES(?,?,?,?,?)", (current["id"], session["user"]["id"], kind, amount, request.form.get("note", "").strip()[:200] or kind))
        db.commit(); audit("CASH_MOVEMENT", kind+" · "+str(amount)); flash("Movimentação registrada.", "success")
    except ValueError as e:
        db.rollback(); flash(str(e), "danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao movimentar caixa.")
        flash("Não foi possível registrar a movimentação. Tente novamente.", "danger")
    return redirect(url_for("cash.index"))

@cash_bp.post("/close")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def close_cash():
    db = tenant_db()
    expired = expire_stale_checkouts(db)
    if expired:
        audit("PAYMENT_CHECKOUTS_EXPIRED", f"{expired} checkout(s) sem pagamento liberaram as reservas.")
    db.execute("BEGIN IMMEDIATE")
    current = row("SELECT * FROM cash_sessions WHERE status='OPEN' LIMIT 1")
    if not current:
        db.rollback(); flash("Não há caixa aberto.", "danger"); return redirect(url_for("cash.index"))
    if db.execute("SELECT 1 FROM payment_checkouts WHERE cash_id=? AND status='PENDING' LIMIT 1", (current["id"],)).fetchone():
        db.rollback(); flash("Há pagamentos online aguardando confirmação. Consulte-os antes de fechar o caixa.", "warning")
        return redirect(url_for("cash.index"))
    payments = rows("SELECT p.method, SUM(p.amount_cents) AS total FROM payments p JOIN sales s ON s.id=p.sale_id WHERE s.cash_id=? AND s.status='COMPLETED' GROUP BY p.method", (current["id"],))
    moves = rows("SELECT kind, SUM(amount_cents) AS total FROM cash_moves WHERE cash_id=? GROUP BY kind", (current["id"],))
    expected = current["opening_cents"] + sum(x["total"] for x in payments if x["method"] == "DINHEIRO")
    expected += sum(x["total"] for x in moves if x["kind"] == "SUPRIMENTO")
    expected -= sum(x["total"] for x in moves if x["kind"] == "SANGRIA")
    try:
        counted=cents(request.form.get("closing", "0"))
    except ValueError as e:
        db.rollback(); flash(str(e), "danger"); return redirect(url_for("cash.index"))
    db.execute("UPDATE cash_sessions SET status='CLOSED',closed_by=?,closing_cents=?,closed_at=CURRENT_TIMESTAMP WHERE id=?", (session["user"]["id"], counted, current["id"]))
    db.commit(); audit("CASH_CLOSED", "diferença="+str(counted-expected)); flash(f"Caixa fechado. Diferença: {fmt(counted-expected)}.", "info")
    return redirect(url_for("cash.index"))
