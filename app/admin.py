import sqlite3
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for
from .db import master_db, audit, write_audit
from .services.accounts import create_company, add_user, valid_email, valid_password
from .services.company import save_company_details
from .services.money import cents
from .security import roles_required
from .services.clients import only_digits

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _company_id(user):
    """Empresa em contexto: a do gestor da loja ou a selecionada pelo ADMIN master."""
    if user["role"] in ("ADMIN_LOJA", "LOJA"):
        return user.get("company_id")
    return (session.get("company") or {}).get("id")


@admin_bp.get("/companies")
@roles_required("ADMIN")
def companies():
    items = [dict(x) for x in master_db().execute("SELECT c.*, (SELECT count(*) FROM users u WHERE u.company_id=c.id) AS user_count FROM companies c ORDER BY c.name").fetchall()]
    return render_template("companies.html", companies=items)

@admin_bp.route("/companies/new", methods=["GET", "POST"])
@roles_required("ADMIN")
def new_company():
    if request.method == "POST":
        try:
            limit = cents(request.form.get("annual_limit", "81000"))
            if limit <= 0: raise ValueError("O limite anual precisa ser maior que zero.")
            name = request.form.get("owner_name", "")
            email = request.form.get("owner_email", "").strip().lower()
            password = request.form.get("owner_password", "")
            company_name = request.form.get("name", "").strip()
            document = request.form.get("document", "").strip()
            pwa_pedidos_ativo = 1 if request.form.get("pwa_pedidos_ativo") == "1" else 0
            if not 2 <= len(company_name) <= 150:
                raise ValueError("O nome da empresa precisa ter entre 2 e 150 caracteres.")
            if len(document) > 50:
                raise ValueError("O documento da empresa deve ter até 50 caracteres.")
            if any((name.strip(), email, password)) and not all((name.strip(), email, password)):
                raise ValueError("Para criar o usuário inicial, preencha nome, e-mail e senha.")
            if password:
                if not 2 <= len(name.strip()) <= 150:
                    raise ValueError("O nome do usuário precisa ter entre 2 e 150 caracteres.")
                valid_password(password, email)
                email = valid_email(email)
            # Mensagem genérica para não confirmar a existência de um e-mail.
            if email and master_db().execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
                raise ValueError("Não foi possível concluir o cadastro com os dados informados.")
            company_id = create_company(current_app._get_current_object(), company_name, document, limit)
            master_db().execute(
                "UPDATE companies SET pwa_pedidos_ativo=? WHERE id=?", (pwa_pedidos_ativo, company_id))
            if pwa_pedidos_ativo:
                write_audit(session["user"]["id"], company_id, "ADMIN_TOGGLE_PWA_EMPRESA",
                            f"empresa={company_id}; pwa_pedidos_ativo=1")
            master_db().commit()
            if name.strip() and email and password:
                add_user(name, email, password, "ADMIN_LOJA", company_id)
            flash("Empresa criada com base de dados isolada.", "success")
            return redirect(url_for("admin.companies"))
        except ValueError as e:
            flash(str(e), "danger")
        except sqlite3.IntegrityError:
            flash("Não foi possível salvar: confira se o e-mail ou documento já está cadastrado.", "danger")
        except Exception:
            current_app.logger.exception("Falha ao criar empresa.")
            flash("Não foi possível criar a empresa. Tente novamente.", "danger")
    return render_template("company_form.html")

@admin_bp.post("/companies/<int:company_id>/select")
@roles_required("ADMIN")
def select_company(company_id):
    company = master_db().execute("SELECT id,name,annual_limit_cents FROM companies WHERE id=? AND active=1", (company_id,)).fetchone()
    if not company:
        abort(404)
    session["company"] = dict(company)
    flash("Contexto da empresa selecionado.", "info")
    if request.form.get("next") == "users":
        return redirect(url_for("admin.users"))
    return redirect(url_for("main.dashboard"))

@admin_bp.post("/companies/<int:company_id>/toggle")
@roles_required("ADMIN")
def toggle_company(company_id):
    master_db().execute("UPDATE companies SET active=1-active WHERE id=?", (company_id,))
    master_db().execute("DELETE FROM auth_sessions WHERE user_id IN (SELECT id FROM users WHERE company_id=?)", (company_id,))
    master_db().commit()
    flash("Situação da empresa atualizada.", "success")
    return redirect(url_for("admin.companies"))

@admin_bp.route("/companies/<int:company_id>/limit", methods=["GET", "POST"])
@roles_required("ADMIN", "ADMIN_LOJA")
def company_limit(company_id):
    actor = session["user"]
    if actor["role"] == "ADMIN_LOJA" and company_id != actor["company_id"]:
        abort(403)
    company = master_db().execute(
        "SELECT id,name,annual_limit_cents,active FROM companies WHERE id=?", (company_id,)
    ).fetchone()
    if not company:
        abort(404)
    if request.method == "POST":
        try:
            limit = cents(request.form.get("annual_limit", ""))
            if limit <= 0:
                raise ValueError("O limite anual precisa ser maior que zero.")
            master_db().execute("UPDATE companies SET annual_limit_cents=? WHERE id=?", (limit, company_id))
            master_db().commit()
            write_audit(actor["id"], company_id, "COMPANY_LIMIT_UPDATED",
                        f"limite {company['annual_limit_cents']} -> {limit}")
            flash("Limite anual atualizado.", "success")
            if actor["role"] == "ADMIN_LOJA":
                return redirect(url_for("main.dashboard"))
            return redirect(url_for("admin.companies"))
        except ValueError as error:
            flash(str(error), "danger")
        except sqlite3.Error:
            master_db().rollback()
            current_app.logger.exception("Falha ao atualizar o limite anual.")
            flash("Não foi possível atualizar o limite. Tente novamente.", "danger")
    return render_template("company_limit.html", target=company)


@admin_bp.route("/companies/<int:company_id>/details", methods=["GET", "POST"])
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def company_details(company_id):
    actor = session["user"]
    if actor["role"] != "ADMIN" and company_id != actor.get("company_id"):
        abort(403)
    company = master_db().execute(
        "SELECT id,name,document,db_key,pwa_pedidos_ativo,phone,zip,street,number,complement,district,city,state "
        "FROM companies WHERE id=?",
        (company_id,),
    ).fetchone()
    if not company:
        abort(404)
    if request.method == "POST":
        try:
            save_company_details(master_db(), company_id, request.form)
            if actor["role"] == "ADMIN":
                pwa_pedidos_ativo = 1 if request.form.get("pwa_pedidos_ativo") == "1" else 0
                if pwa_pedidos_ativo != company["pwa_pedidos_ativo"]:
                    master_db().execute(
                        "UPDATE companies SET pwa_pedidos_ativo=? WHERE id=?",
                        (pwa_pedidos_ativo, company_id))
                    write_audit(actor["id"], company_id, "ADMIN_TOGGLE_PWA_EMPRESA",
                                f"empresa={company_id}; pwa_pedidos_ativo={pwa_pedidos_ativo}")
            master_db().commit()
            write_audit(actor["id"], company_id, "COMPANY_DETAILS_UPDATED",
                        "Dados comerciais e endereço da loja atualizados.")
            flash("Dados da loja atualizados. Eles já aparecem nos próximos comprovantes.", "success")
            if actor["role"] == "ADMIN":
                return redirect(url_for("admin.companies"))
            return redirect(url_for("admin.company_details", company_id=company_id))
        except ValueError as error:
            master_db().rollback()
            flash(str(error), "danger")
        except sqlite3.Error:
            master_db().rollback()
            current_app.logger.exception("Falha ao salvar os dados da loja.")
            flash("Não foi possível salvar os dados da loja. Tente novamente.", "danger")
    if request.method == "POST":
        # Mantém o que foi digitado quando a validação precisa ser corrigida.
        target = dict(company)
        for field in ("document", "phone", "zip", "street", "number", "complement",
                      "district", "city", "state"):
            target[field] = request.form.get(field, "")
    else:
        target = company
    pwa_link = ""
    if company["pwa_pedidos_ativo"]:
        pwa_link = url_for("pwa_site.loja", db_key=company["db_key"], _external=True)
    return render_template("company_details.html", target=target, pwa_link=pwa_link)


@admin_bp.route("/users", methods=["GET", "POST"])
@roles_required("ADMIN", "LOJA")
def users():
    user = session["user"]
    company_id = _company_id(user)
    if not company_id:
        flash("Selecione uma empresa antes de administrar usuários.", "warning")
        return redirect(url_for("admin.companies"))
    if request.method == "POST":
        try:
            role = request.form.get("role", "")
            if user["role"] == "LOJA":
                allowed_roles = {"VENDEDOR"}
            elif user["role"] == "ADMIN_LOJA":
                allowed_roles = {"LOJA", "VENDEDOR"}
            else:
                allowed_roles = {"ADMIN_LOJA", "LOJA", "VENDEDOR"}
            if role not in allowed_roles:
                raise ValueError("Perfil inválido para o seu nível de acesso.")
            email = request.form.get("email", "")
            add_user(request.form.get("name", ""), email,
                request.form.get("password", ""), role, company_id)
            audit("USER_CREATED", f"email={email}; perfil={role}")
            flash("Usuário criado.", "success")
            return redirect(url_for("admin.users"))
        except ValueError as e:
            flash(str(e), "danger")
        except sqlite3.IntegrityError:
            flash("Este e-mail já está cadastrado ou os dados informados são inválidos.", "danger")
        except Exception:
            current_app.logger.exception("Falha ao criar usuário.")
            flash("Não foi possível criar o usuário. Tente novamente.", "danger")
    items = [dict(x) for x in master_db().execute("SELECT id,name,email,role,active,created_at FROM users WHERE company_id=? ORDER BY name", (company_id,)).fetchall()]
    for item in items:
        item["can_edit_role"] = (
            user["role"] == "ADMIN"
            or (user["role"] == "ADMIN_LOJA" and item["role"] in ("LOJA", "VENDEDOR"))
        )
        item["can_toggle"] = item["id"] != user["id"] and (
            user["role"] == "ADMIN"
            or (user["role"] == "ADMIN_LOJA" and item["role"] in ("LOJA", "VENDEDOR"))
            or (user["role"] == "LOJA" and item["role"] == "VENDEDOR")
        )
    return render_template("users.html", users=items,
        allow_loja=user["role"] in ("ADMIN", "ADMIN_LOJA"),
        allow_admin_loja=user["role"] == "ADMIN")

@admin_bp.post("/users/<int:user_id>/role")
@roles_required("ADMIN", "ADMIN_LOJA")
def change_user_role(user_id):
    actor = session["user"]
    company_id = _company_id(actor)
    if not company_id:
        flash("Selecione uma empresa antes de administrar usuários.", "warning")
        return redirect(url_for("admin.companies"))
    role = request.form.get("role", "")
    allowed_roles = ({"ADMIN_LOJA", "LOJA", "VENDEDOR"} if actor["role"] == "ADMIN"
                     else {"LOJA", "VENDEDOR"})
    if role not in allowed_roles:
        flash("Perfil inválido para o seu nível de acesso.", "danger")
        return redirect(url_for("admin.users"))
    target = master_db().execute(
        "SELECT role FROM users WHERE id=? AND company_id=? AND role!='ADMIN'",
        (user_id, company_id)).fetchone()
    if not target:
        flash("Usuário não encontrado ou fora do seu escopo de gestão.", "warning")
        return redirect(url_for("admin.users"))
    if actor["role"] == "ADMIN_LOJA" and target["role"] == "ADMIN_LOJA":
        flash("Somente o administrador master pode alterar um Admin Loja.", "warning")
        return redirect(url_for("admin.users"))
    if target["role"] == role:
        flash("O usuário já está com esse perfil.", "info")
        return redirect(url_for("admin.users"))
    master_db().execute("UPDATE users SET role=? WHERE id=? AND company_id=?", (role, user_id, company_id))
    master_db().execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
    write_audit(actor["id"], company_id, "USER_ROLE_UPDATED", f"user={user_id}; {target['role']} -> {role}")
    master_db().commit()
    flash("Perfil atualizado. O usuário precisará entrar novamente.", "success")
    return redirect(url_for("admin.users"))

@admin_bp.post("/users/<int:user_id>/toggle")
@roles_required("ADMIN", "LOJA")
def toggle_user(user_id):
    user = session["user"]
    if user_id == user["id"]:
        flash("Não é possível desativar a própria conta nesta sessão.", "warning")
        return redirect(url_for("admin.users"))
    company_id = _company_id(user)
    if user["role"] == "ADMIN":
        changed = master_db().execute(
            "UPDATE users SET active=1-active WHERE id=? AND company_id=? AND role!='ADMIN'",
            (user_id, company_id)).rowcount
    elif user["role"] == "ADMIN_LOJA":
        changed = master_db().execute(
            "UPDATE users SET active=1-active WHERE id=? AND company_id=? AND role IN ('LOJA','VENDEDOR')",
            (user_id, company_id)).rowcount
    else:
        changed = master_db().execute(
            "UPDATE users SET active=1-active WHERE id=? AND company_id=? AND role='VENDEDOR'",
            (user_id, company_id)).rowcount
    if changed:
        master_db().execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
        audit("USER_TOGGLED", f"user={user_id}")
        flash("Acesso do usuário atualizado.", "success")
    else:
        flash("Usuário não encontrado ou fora do seu escopo de gestão.", "warning")
    master_db().commit()
    return redirect(url_for("admin.users"))
