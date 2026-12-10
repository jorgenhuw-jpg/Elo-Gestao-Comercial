from flask import flash, redirect, url_for, session, abort
from functools import wraps
from ..db import tenant_db

def company_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = session.get("user", {})
        company = session.get("company")
        if user.get("role") != "ADMIN" and not company:
            flash("Este usuário não está vinculado a uma empresa.", "danger")
            return redirect(url_for("auth.login"))
        if user.get("role") == "ADMIN" and not company:
            flash("Selecione uma empresa no painel administrador para acessar os dados.", "warning")
            return redirect(url_for("admin.companies"))
        if user.get("role") != "ADMIN" and user.get("company_id") != company.get("id"):
            abort(403)
        from ..db import master_db
        active = master_db().execute("SELECT active FROM companies WHERE id=?", (company.get("id"),)).fetchone()
        if not active or not active["active"]:
            session.clear()
            abort(403)
        return view(*args, **kwargs)
    return wrapped

def rows(query, args=()):
    return [dict(r) for r in tenant_db().execute(query, args).fetchall()]

def row(query, args=()):
    r = tenant_db().execute(query, args).fetchone()
    return dict(r) if r else None
