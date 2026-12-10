"""Contas, autenticação e provisionamento de empresas."""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from functools import lru_cache

from flask import current_app, request
from werkzeug.security import check_password_hash, generate_password_hash

from ..db import create_tenant, master_db, write_audit
from . import totp
from .clients import normalize_document

MAX_PASSWORD_LENGTH = 256
LOGIN_WINDOW_SECONDS = 10 * 60
LOGIN_BLOCK_SECONDS = 15 * 60
MAX_LOGIN_ATTEMPTS = 8
RECOVERY_CODE_COUNT = 10
# Sem caracteres ambíguos (0/O, 1/I/L) para facilitar a digitação manual.
RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# Barra as senhas mais previsíveis antes da checagem de composição.
COMMON_PASSWORDS = {
    "123456789012", "1234567890123", "senha123456", "senha12345678",
    "password1234", "qwerty123456", "1q2w3e4r5t6y", "admin1234567",
    "administrador", "brasil123456", "abcd12345678", "euteamo123456",
}


def valid_password(password, email=None):
    if not isinstance(password, str) or len(password) < 12:
        raise ValueError("A senha precisa ter pelo menos 12 caracteres.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"A senha pode ter no máximo {MAX_PASSWORD_LENGTH} caracteres.")
    if password.lower() in COMMON_PASSWORDS or len(set(password)) < 6:
        raise ValueError("Escolha uma senha menos previsível.")
    classes = sum(bool(re.search(pattern, password))
                  for pattern in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    if classes < 3:
        raise ValueError("Use ao menos três tipos de caractere: minúsculas, maiúsculas, números e símbolos.")
    if email:
        local = (email.split("@")[0] or "").lower()
        if len(local) >= 4 and local in password.lower():
            raise ValueError("A senha não pode conter o seu e-mail.")


def valid_email(email):
    normalized = (email or "").strip().lower()
    if len(normalized) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
        raise ValueError("Informe um e-mail válido, como nome@exemplo.com.")
    return normalized


def _valid_name(name):
    name = (name or "").strip()
    if len(name) < 2 or len(name) > 150:
        raise ValueError("O nome precisa ter entre 2 e 150 caracteres.")
    return name


def create_admin(app, name, email, password):
    email = valid_email(email)
    valid_password(password, email)
    name = _valid_name(name)
    from ..db import _connect
    conn = _connect(app.config["MASTER_DB"])
    try:
        conn.execute("INSERT INTO users(name,email,password_hash,role) VALUES(?,?,?,'ADMIN')",
                     (name, email, generate_password_hash(password)))
        conn.commit()
    finally:
        conn.close()


@lru_cache(maxsize=1)
def _dummy_password_hash():
    return generate_password_hash(secrets.token_urlsafe(32))


def _login_identity_key(kind, value):
    secret = current_app.config["SECRET_KEY"]
    secret = secret.encode("utf-8") if isinstance(secret, str) else secret
    identity = f"{kind}:{value}".encode("utf-8", "replace")
    return hmac.new(secret, identity, hashlib.sha256).hexdigest()


def _login_blocked(identity_key, now):
    row = master_db().execute(
        "SELECT blocked_until FROM login_attempts WHERE identity_key=?", (identity_key,)
    ).fetchone()
    return bool(row and row["blocked_until"] and row["blocked_until"] > now)


def _record_login_failure(identity_key, now, max_attempts=MAX_LOGIN_ATTEMPTS):
    db = master_db()
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT attempts,window_started FROM login_attempts WHERE identity_key=?",
        (identity_key,),
    ).fetchone()
    if not row or now - row["window_started"] >= LOGIN_WINDOW_SECONDS:
        attempts, started = 1, now
    else:
        attempts, started = row["attempts"] + 1, row["window_started"]
    blocked_until = now + LOGIN_BLOCK_SECONDS if attempts >= max_attempts else None
    db.execute(
        "INSERT INTO login_attempts(identity_key,attempts,window_started,blocked_until) VALUES(?,?,?,?) "
        "ON CONFLICT(identity_key) DO UPDATE SET attempts=excluded.attempts, "
        "window_started=excluded.window_started, blocked_until=excluded.blocked_until",
        (identity_key, attempts, started, blocked_until),
    )
    db.execute("DELETE FROM login_attempts WHERE window_started<?", (now - 86400,))
    db.commit()


def _new_recovery_code():
    raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
    return raw[:5] + "-" + raw[5:]


def normalize_recovery_code(value):
    """Aceita o código com ou sem hífen/espaços e devolve o formato canônico."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(value or "")).upper()
    if len(cleaned) != 10:
        return None
    return cleaned[:5] + "-" + cleaned[5:]


def _recovery_hashes(user_id):
    row = master_db().execute(
        "SELECT totp_recovery_hashes FROM users WHERE id=?", (user_id,)
    ).fetchone()
    if not row or not row["totp_recovery_hashes"]:
        return []
    try:
        hashes = json.loads(row["totp_recovery_hashes"])
    except (TypeError, ValueError):
        return []
    return [item for item in hashes if isinstance(item, str)]


def recovery_remaining(user_id):
    """Quantos códigos de recuperação ainda podem ser usados."""
    return len(_recovery_hashes(user_id))


def issue_recovery_codes(user_id):
    """Gera novos códigos, guarda apenas o hash e devolve o texto uma única vez."""
    codes = [_new_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    hashes = [generate_password_hash(code) for code in codes]
    db = master_db()
    db.execute(
        "UPDATE users SET totp_recovery_hashes=? WHERE id=?",
        (json.dumps(hashes), user_id),
    )
    db.commit()
    return codes


def consume_recovery_code(user_id, code):
    """Valida e invalida um código de recuperação (uso único)."""
    normalized = normalize_recovery_code(code)
    if not normalized:
        return False
    hashes = _recovery_hashes(user_id)
    for index, stored in enumerate(hashes):
        if check_password_hash(stored, normalized):
            remaining = hashes[:index] + hashes[index + 1:]
            db = master_db()
            db.execute(
                "UPDATE users SET totp_recovery_hashes=? WHERE id=?",
                (json.dumps(remaining), user_id),
            )
            db.commit()
            return True
    return False


def authenticate(email, password, otp_code=None, is_2fa_stage=False):
    email = (email or "").strip().lower()[:254]
    now = time.time()
    account_key = _login_identity_key("account", email)
    ip_key = _login_identity_key("ip", request.remote_addr or "unknown")
    
    if _login_blocked(account_key, now) or _login_blocked(ip_key, now):
        return None

    row = master_db().execute(
        "SELECT id,name,email,password_hash,role,company_id,active,totp_secret,totp_enabled "
        "FROM users WHERE email=?",
        (email,),
    ).fetchone()

    if not row or not row["active"]:
        check_password_hash(_dummy_password_hash(), "dummy_pass")
        return None

    # Se estivermos na primeira etapa (validação de senha)
    if not is_2fa_stage:
        if not check_password_hash(row["password_hash"], password or ""):
            _record_login_failure(account_key, now)
            _record_login_failure(ip_key, now, max_attempts=50)
            return None

        # Senha correta. Agora checamos se o 2FA é necessário.
        if row["totp_enabled"]:
            return "2FA_REQUIRED"
    elif not row["totp_enabled"]:
        # O estado do 2FA mudou entre a senha e o código. Exige login novo.
        return None

    # A segunda etapa só existe quando o TOTP está ativo e é sempre exigido.
    # Um código de recuperação de uso único vale como alternativa ao TOTP.
    if row["totp_enabled"]:
        supplied = (otp_code or "").strip()
        recovery_used = False
        if supplied and totp.verify(row["totp_secret"] or "", supplied):
            pass
        elif supplied and consume_recovery_code(row["id"], supplied):
            recovery_used = True
        else:
            _record_login_failure(account_key, now)
            return None
        if recovery_used:
            write_audit(
                row["id"], row["company_id"], "TOTP_RECOVERY_USED",
                "Login concluído com um código de recuperação de 2FA.",
            )

    db = master_db()
    db.execute("DELETE FROM login_attempts WHERE identity_key IN (?,?)", (account_key, ip_key))
    db.commit()
    user = {key: row[key] for key in ("id", "name", "role", "company_id")}
    if user["role"] == "ADMIN":
        return user, None
    company = db.execute(
        "SELECT id,name,annual_limit_cents FROM companies WHERE id=? AND active=1",
        (user["company_id"],),
    ).fetchone()
    if not company:
        return None
    company_session = {key: company[key] for key in ("id", "name", "annual_limit_cents")}
    return user, company_session


def create_company(app, name, document, limit_cents):
    name = _valid_name(name)
    document = normalize_document(document)
    if len(document) > 50:
        raise ValueError("O documento da empresa deve ter até 50 caracteres.")
    if not isinstance(limit_cents, int) or limit_cents <= 0:
        raise ValueError("O limite anual precisa ser maior que zero.")

    db_key = "loja_" + secrets.token_hex(12)
    tenant_path = os.path.join(app.config["TENANT_DIR"], db_key + ".sqlite3")
    create_tenant(app, db_key)
    try:
        conn = master_db()
        cur = conn.execute(
            "INSERT INTO companies(name,document,db_key,annual_limit_cents) VALUES(?,?,?,?)",
            (name, document, db_key, limit_cents),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        try:
            os.remove(tenant_path)
        except OSError:
            current_app.logger.exception("Não foi possível remover o banco de uma empresa não provisionada.")
        raise


def add_user(name, email, password, role, company_id):
    email = valid_email(email)
    valid_password(password, email)
    name = _valid_name(name)
    if role not in ("ADMIN_LOJA", "LOJA", "VENDEDOR"):
        raise ValueError("Perfil inválido.")
    if not master_db().execute(
            "SELECT id FROM companies WHERE id=? AND active=1", (company_id,)).fetchone():
        raise ValueError("Empresa não encontrada ou inativa.")
    master_db().execute(
        "INSERT INTO users(name,email,password_hash,role,company_id) VALUES(?,?,?,?,?)",
        (name, email, generate_password_hash(password), role, company_id),
    )
    master_db().commit()


def totp_state(user_id):
    """Situação do segundo fator do usuário."""
    row = master_db().execute(
        "SELECT totp_secret,totp_enabled FROM users WHERE id=?", (user_id,)
    ).fetchone()
    if not row:
        return {"enabled": False, "secret": None}
    return {"enabled": bool(row["totp_enabled"]), "secret": row["totp_secret"]}


def enable_totp(user_id, secret):
    """Ativa o TOTP e devolve os códigos de recuperação recém-gerados (uma vez)."""
    if not secret:
        raise ValueError("Segredo inválido.")
    master_db().execute("UPDATE users SET totp_secret=?,totp_enabled=1 WHERE id=?",
                        (secret, user_id))
    master_db().commit()
    return issue_recovery_codes(user_id)


def disable_totp(user_id):
    master_db().execute(
        "UPDATE users SET totp_secret=NULL,totp_enabled=0,totp_recovery_hashes=NULL WHERE id=?",
        (user_id,),
    )
    master_db().commit()


def change_password(user_id, current_password, new_password):
    """Troca a senha do próprio usuário e encerra todas as sessões dele."""
    row = master_db().execute(
        "SELECT email,password_hash FROM users WHERE id=? AND active=1", (user_id,)
    ).fetchone()
    if not row or not check_password_hash(row["password_hash"], current_password or ""):
        raise ValueError("A senha atual está incorreta.")
    valid_password(new_password, row["email"])
    if check_password_hash(row["password_hash"], new_password):
        raise ValueError("A nova senha precisa ser diferente da senha atual.")
    db = master_db()
    db.execute("UPDATE users SET password_hash=? WHERE id=?",
               (generate_password_hash(new_password), user_id))
    db.execute("DELETE FROM auth_sessions WHERE user_id=?", (user_id,))
    db.commit()
