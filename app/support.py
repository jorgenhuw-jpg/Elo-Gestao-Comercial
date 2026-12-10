"""Contatos de suporte mantidos pela própria empresa."""
import re
from urllib.parse import urlparse
from flask import Blueprint, flash, redirect, render_template, request, url_for
from .db import tenant_db
from .security import require_login, roles_required
from .services.common import company_required, rows

support_bp=Blueprint("support",__name__,url_prefix="/support")

@support_bp.get("/")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def index():
    return render_template("support.html",contacts=rows("SELECT * FROM support_contacts WHERE active=1 ORDER BY name"))

@support_bp.post("/save")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def save():
    name=request.form.get("name","").strip(); url=request.form.get("remotely_url","").strip()
    if not name:
        flash("Informe o nome do técnico.","danger"); return redirect(url_for("support.index"))
    if len(url) > 2048 or any(ord(char) < 33 or ord(char) == 127 for char in url) or "\\" in url:
        flash("O endereço do Remotely é inválido.","danger"); return redirect(url_for("support.index"))
    try:
        parsed = urlparse(url)
        # Aceita apenas HTTPS com hostname DNS simples, sem credenciais na URL.
        valid_url = (parsed.scheme == "https" and parsed.hostname and parsed.netloc
                     and not parsed.username and not parsed.password
                     and re.fullmatch(r"[A-Za-z0-9.-]+", parsed.hostname) is not None
                     and "." in parsed.hostname)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            valid_url = False
    except ValueError:
        valid_url = False
    if url and not valid_url:
        flash("O endereço do Remotely precisa ser uma URL HTTPS válida.","danger"); return redirect(url_for("support.index"))
    db=tenant_db(); cid=request.form.get("id","")
    values=(name,request.form.get("specialty","").strip(),request.form.get("phone","").strip(),request.form.get("email","").strip(),url)
    if cid:
        db.execute("UPDATE support_contacts SET name=?,specialty=?,phone=?,email=?,remotely_url=? WHERE id=?",(*values,cid))
    else:
        db.execute("INSERT INTO support_contacts(name,specialty,phone,email,remotely_url) VALUES(?,?,?,?,?)",values)
    db.commit(); flash("Contato de suporte salvo.","success"); return redirect(url_for("support.index"))

@support_bp.post("/<int:contact_id>/deactivate")
@require_login
@roles_required("ADMIN","LOJA")
@company_required
def deactivate(contact_id):
    tenant_db().execute("UPDATE support_contacts SET active=0 WHERE id=?",(contact_id,)); tenant_db().commit()
    flash("Contato removido da lista ativa.","success"); return redirect(url_for("support.index"))
