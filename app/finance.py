"""Fluxo financeiro simples, independente dos recebimentos de vendas."""
import sqlite3
from datetime import date
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from .db import DEFAULT_ANNUAL_LIMIT_CENTS, tenant_db, audit
from .services.common import company_required, row, rows
from .services.money import cents, fmt
from .security import require_login, roles_required

finance_bp=Blueprint("finance",__name__,url_prefix="/finance")

@finance_bp.get("/")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def index():
    month=request.args.get("month",date.today().strftime("%Y-%m"))
    entries=rows("SELECT * FROM financial_entries WHERE strftime('%Y-%m',COALESCE(paid_at,due_date,created_at))=? ORDER BY id DESC",(month,))
    income=row("SELECT COALESCE(SUM(amount_cents),0) AS total FROM financial_entries WHERE kind='ENTRADA' AND paid_at IS NOT NULL AND strftime('%Y-%m',paid_at)=?",(month,))
    expenses=row("SELECT COALESCE(SUM(amount_cents),0) AS total FROM financial_entries WHERE kind='SAIDA' AND paid_at IS NOT NULL AND strftime('%Y-%m',paid_at)=?",(month,))
    sales=row("SELECT COALESCE(SUM(total_cents),0) AS total FROM sales WHERE status='COMPLETED' AND strftime('%Y-%m',created_at)=?",(month,))
    annual=row("SELECT COALESCE(SUM(total_cents),0) AS total FROM sales WHERE status='COMPLETED' AND strftime('%Y',created_at)=strftime('%Y','now','localtime')")
    return render_template("finance.html",entries=entries,month=month,income=income,expenses=expenses,sales=sales,annual=annual,limit=session.get('company',{}).get('annual_limit_cents',DEFAULT_ANNUAL_LIMIT_CENTS),fmt=fmt)

@finance_bp.post("/save")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def save():
    db=tenant_db()
    try:
        kind=request.form.get("kind"); amount=cents(request.form.get("amount"))
        if kind not in ("ENTRADA","SAIDA") or amount<=0: raise ValueError("Tipo e valor são obrigatórios.")
        paid=request.form.get("paid") == "on"
        db.execute("INSERT INTO financial_entries(kind,category,description,amount_cents,due_date,paid_at,user_id) VALUES(?,?,?,?,?,?,?)",
            (kind,request.form.get("category","").strip() or "Geral",request.form.get("description","").strip() or "Sem descrição",amount,request.form.get("due_date") or None,date.today().isoformat() if paid else None,session["user"]["id"]))
        db.commit(); audit("FINANCE_ENTRY", kind+" · "+request.form.get("description","")[:150]); flash("Lançamento registrado.","success")
    except ValueError as e:
        db.rollback(); flash(str(e),"danger")
    except sqlite3.Error:
        db.rollback()
        current_app.logger.exception("Falha ao salvar lançamento financeiro.")
        flash("Não foi possível salvar o lançamento. Tente novamente.", "danger")
    return redirect(url_for("finance.index"))

@finance_bp.post("/<int:entry_id>/pay")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def pay(entry_id):
    tenant_db().execute("UPDATE financial_entries SET paid_at=date('now','localtime') WHERE id=? AND paid_at IS NULL",(entry_id,)); tenant_db().commit()
    flash("Lançamento marcado como pago.","success"); return redirect(url_for("finance.index"))
