import time
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from .db import master_db, write_audit
from .services import totp
from .services.accounts import (
    authenticate, change_password, disable_totp, enable_totp, issue_recovery_codes,
    recovery_remaining, totp_state,
)
from .security import (
    login_throttled, require_login, revoke_login_session, start_login_session,
)

auth_bp = Blueprint("auth", __name__)

# Tempo máximo entre a senha correta e a digitação do código TOTP.
PRE_AUTH_TTL_SECONDS = 300

@auth_bp.route("/", methods=["GET", "POST"])
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if login_throttled(request.remote_addr):
            abort(429, "Muitas tentativas em pouco tempo. Aguarde e tente novamente.")

        email = request.form.get("email", "")
        password = request.form.get("password", "")

        _clear_pre_auth()
        result = authenticate(email, password, otp_code=None)

        if result == "2FA_REQUIRED":
            # A segunda etapa fica vinculada a esta sessão (cookie opaco no
            # servidor) e expira em poucos minutos.
            session["pre_auth_user"] = email
            session["pre_auth_at"] = time.time()
            return render_template("login_2fa.html")

        if result:
            user, company = result
            return _complete_login(user, company)

        flash("E-mail ou senha inválidos.", "danger")
    else:
        _clear_pre_auth()
    return render_template("login.html")


@auth_bp.route("/login/2fa", methods=["POST"])
def login_2fa():
    email = session.get("pre_auth_user")
    started = session.get("pre_auth_at")

    if (not isinstance(email, str) or not isinstance(started, (int, float))
            or time.time() - started > PRE_AUTH_TTL_SECONDS):
        _clear_pre_auth()
        flash("A verificação expirou. Entre novamente.", "warning")
        return redirect(url_for("auth.login"))

    if login_throttled(request.remote_addr):
        abort(429, "Muitas tentativas em pouco tempo. Aguarde e tente novamente.")

    otp = request.form.get("otp", "") or request.form.get("recovery_code", "")
    result = authenticate(email, None, otp_code=otp, is_2fa_stage=True)

    if result and result != "2FA_REQUIRED":
        user, company = result
        _clear_pre_auth()
        return _complete_login(user, company)

    flash("Código de segurança inválido.", "danger")
    return render_template("login_2fa.html")

def _clear_pre_auth():
    session.pop("pre_auth_user", None)
    session.pop("pre_auth_at", None)


def _setup_session(user, company):
    revoke_login_session()
    session.rotate()
    session["user"] = user
    session["company"] = company
    session.permanent = True
    session["auth_token"] = start_login_session(user["id"])

def _complete_login(user, company):
    _setup_session(user, company)
    flash("Bem-vindo, " + user["name"].split()[0] + ".", "success")
    return redirect(url_for("sales.pos") if user["role"] == "VENDEDOR" else url_for("main.dashboard"))

@auth_bp.post("/logout")
def logout():
    revoke_login_session()
    session.clear()
    return redirect(url_for("auth.login"))

@auth_bp.route("/seguranca", methods=["GET", "POST"])
@require_login
def security_2fa():
    """O próprio usuário cadastra e confirma o segundo fator (TOTP)."""
    user = session["user"]
    state = totp_state(user["id"])
    pending = session.get("totp_pending")
    new_recovery_codes = None
    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "start":
            pending = totp.new_secret()
            session["totp_pending"] = pending
            flash("Cadastre o segredo no aplicativo autenticador e confirme com o código de 6 dígitos.", "info")
        elif action == "confirm":
            if not pending:
                flash("Comece o cadastro novamente.", "warning")
            elif totp.verify(pending, request.form.get("code", "")):
                new_recovery_codes = enable_totp(user["id"], pending)
                session.pop("totp_pending", None)
                pending = None
                state = {"enabled": True, "secret": None}
                write_audit(
                    user["id"], user.get("company_id"), "TOTP_ENABLED",
                    "Verificação em duas etapas ativada.",
                )
                flash("Verificação em duas etapas ativada. Guarde os códigos de recuperação.", "success")
            else:
                flash("Código incorreto. Confira o relógio do aparelho e tente novamente.", "danger")
        elif action == "regenerate_recovery":
            if not state["enabled"]:
                flash("Ative a verificação em duas etapas antes de gerar códigos.", "warning")
            elif totp.verify(state["secret"] or "", request.form.get("code", "")):
                new_recovery_codes = issue_recovery_codes(user["id"])
                write_audit(
                    user["id"], user.get("company_id"), "TOTP_RECOVERY_REGENERATED",
                    "Códigos de recuperação de 2FA regenerados.",
                )
                flash("Novos códigos gerados. Os códigos anteriores não valem mais.", "success")
            else:
                flash("Informe um código válido do aplicativo para gerar novos códigos.", "danger")
        elif action == "change_password":
            new_password = request.form.get("new_password", "")
            if new_password != request.form.get("confirm_password", ""):
                flash("A confirmação da nova senha não confere.", "danger")
            else:
                try:
                    change_password(
                        user["id"],
                        request.form.get("current_password", ""),
                        new_password,
                    )
                except ValueError as error:
                    flash(str(error), "danger")
                else:
                    write_audit(
                        user["id"], user.get("company_id"), "PASSWORD_CHANGED",
                        "Senha alterada pelo próprio usuário.",
                    )
                    _setup_session(user, session.get("company"))
                    flash("Senha alterada. As outras sessões foram encerradas.", "success")
        elif action == "disable":
            if not state["enabled"]:
                flash("A verificação em duas etapas não está ativa.", "warning")
            elif totp.verify(state["secret"] or "", request.form.get("code", "")):
                disable_totp(user["id"])
                session.pop("totp_pending", None)
                state = {"enabled": False, "secret": None}
                write_audit(
                    user["id"], user.get("company_id"), "TOTP_DISABLED",
                    "Verificação em duas etapas desativada.",
                )
                flash("Verificação em duas etapas desativada.", "success")
            else:
                flash("Informe um código válido para desativar a verificação.", "danger")
        if new_recovery_codes is None:
            return redirect(url_for("auth.security_2fa"))
    email = master_db().execute("SELECT email FROM users WHERE id=?", (user["id"],)).fetchone()["email"]
    provisioning = totp.provisioning_uri(pending, email) if pending else None
    qr_svg = totp.provisioning_qr_svg(pending, email) if pending else None
    return render_template("security.html", state=state, pending=pending,
                           provisioning=provisioning, qr_svg=qr_svg,
                           new_recovery_codes=new_recovery_codes,
                           recovery_remaining=recovery_remaining(user["id"]))
