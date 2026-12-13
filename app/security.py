"""Proteções comuns de requisição, sessão e autorização."""
import hmac
import hashlib
import secrets
import threading
import time
from functools import wraps
from urllib.parse import urlsplit

from flask import abort, current_app, g, redirect, request, session, url_for

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

# O Admin Loja é um gestor de loja com poderes extras apenas na própria empresa.
# A herança evita repetir o perfil em todas as rotas já liberadas para LOJA.
ROLE_INHERITANCE = {"ADMIN_LOJA": frozenset({"ADMIN_LOJA", "LOJA"})}

# Além do prazo absoluto, a sessão expira após este período sem requisições.
IDLE_TIMEOUT_SECONDS = 30 * 60
LOGIN_RATE_WINDOW_SECONDS = 60
LOGIN_RATE_MAX_REQUESTS = 30

_rate_lock = threading.Lock()
_rate_buckets = {}


def rate_limit(key, limit, window):
    """Janela deslizante em memória. Retorna True quando a chave excedeu o limite."""
    now = time.time()
    with _rate_lock:
        if len(_rate_buckets) > 5000:
            for stale in [k for k, v in _rate_buckets.items() if now - v[0] > window]:
                _rate_buckets.pop(stale, None)
        started, count = _rate_buckets.get(key, (now, 0))
        if now - started > window:
            started, count = now, 0
        if count >= limit:
            return True
        _rate_buckets[key] = (started, count + 1)
        return False


def login_throttled(remote_addr):
    """Evita que tentativas repetidas consumam a verificação de senha (custo alto)."""
    if current_app.config.get("TESTING"):
        return False
    return rate_limit("login:" + (remote_addr or "unknown"),
                      LOGIN_RATE_MAX_REQUESTS, LOGIN_RATE_WINDOW_SECONDS)


def csrf_protect():
    # A API do cliente (PWA) usa autenticacao por sessao e sera consumida por
    # frontend separado; isenta do CSRF tradicional (CORS deve ser configurado
    # no proxy/reversa se houver dominio diferente).
    if request.endpoint == "payments.webhook" or (
            request.endpoint and request.endpoint.startswith("cliente_api.")):
        return
    if request.method in SAFE_METHODS:
        session.setdefault("csrf_token", secrets.token_urlsafe(32))
        return

    # A validação de origem complementa o token CSRF e barra formulários
    # disparados de outra origem quando o navegador envia Origin/Referer.
    source = request.headers.get("Origin") or request.headers.get("Referer")
    if source:
        try:
            parsed = urlsplit(source)
        except ValueError:
            abort(400, "Origem da requisição inválida.")
        if (parsed.scheme not in ("http", "https") or not parsed.netloc
                or parsed.username or parsed.password
                or parsed.netloc.casefold() != request.host.casefold()):
            abort(400, "Origem da requisição inválida.")

    expected = session.get("csrf_token", "")
    supplied = request.form.get("csrf_token", "") or request.headers.get("X-CSRF-Token", "")
    if (not isinstance(expected, str) or not isinstance(supplied, str)
            or not expected or not supplied or len(supplied) > 128
            or not hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))):
        abort(400, "Token de segurança inválido. Atualize a página e tente novamente.")


def csrf_token():
    return session.setdefault("csrf_token", secrets.token_urlsafe(32))


def start_login_session(user_id):
    from .db import master_db
    token = secrets.token_urlsafe(32)
    now = time.time()
    db = master_db()
    db.execute("DELETE FROM auth_sessions WHERE expires_at<=?", (now,))
    db.execute("INSERT INTO auth_sessions(token_hash,user_id,expires_at,last_seen) VALUES(?,?,?,?)",
               (hashlib.sha256(token.encode()).hexdigest(), user_id,
                now + current_app.permanent_session_lifetime.total_seconds(), now))
    db.commit()
    return token


def revoke_login_session():
    from .db import master_db
    token = session.get("auth_token")
    if isinstance(token, str):
        master_db().execute("DELETE FROM auth_sessions WHERE token_hash=?",
                            (hashlib.sha256(token.encode()).hexdigest(),))
        master_db().commit()


def _refresh_session_identity():
    """Revalida permissões em cada requisição protegida, inclusive revogações."""
    if getattr(g, "session_identity_checked", False):
        return bool(session.get("user"))
    g.session_identity_checked = True

    saved = session.get("user")
    token = session.get("auth_token")
    if not isinstance(saved, dict) or not saved.get("id") or not isinstance(token, str):
        session.clear()
        return False

    from .db import master_db

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    master = master_db()
    row = master.execute(
        "SELECT u.id,u.name,u.role,u.company_id,u.active,a.last_seen FROM users u "
        "JOIN auth_sessions a ON a.user_id=u.id WHERE a.token_hash=? AND a.expires_at>?",
        (token_hash, now),
    ).fetchone()
    if not row or not row["active"] or row["role"] not in ("ADMIN", "ADMIN_LOJA", "LOJA", "VENDEDOR"):
        session.clear()
        return False

    # Inatividade encerra a sessão mesmo com token e cookie ainda válidos.
    last_seen = row["last_seen"] or now
    if now - last_seen > IDLE_TIMEOUT_SECONDS:
        master.execute("DELETE FROM auth_sessions WHERE token_hash=?", (token_hash,))
        master.commit()
        session.clear()
        return False
    master.execute("UPDATE auth_sessions SET last_seen=? WHERE token_hash=?", (now, token_hash))
    master.commit()

    current_user = {key: row[key] for key in ("id", "name", "role", "company_id")}
    session["user"] = current_user

    if row["role"] in ("ADMIN_LOJA", "LOJA", "VENDEDOR"):
        company = master.execute(
            "SELECT id,name,annual_limit_cents,active FROM companies WHERE id=?",
            (row["company_id"],),
        ).fetchone()
        if not company or not company["active"]:
            session.clear()
            return False
        session["company"] = {
            "id": company["id"],
            "name": company["name"],
            "annual_limit_cents": company["annual_limit_cents"],
        }
    elif session.get("company"):
        selected = session.get("company")
        selected_id = selected.get("id") if isinstance(selected, dict) else None
        company = master.execute(
            "SELECT id,name,annual_limit_cents,active FROM companies WHERE id=?",
            (selected_id,),
        ).fetchone()
        if not company or not company["active"]:
            session.pop("company", None)
        else:
            session["company"] = {
                "id": company["id"],
                "name": company["name"],
                "annual_limit_cents": company["annual_limit_cents"],
            }
    return True


def _login_redirect():
    return redirect(url_for("auth.login"))


def roles_required(*roles):
    allowed = frozenset(roles)

    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not _refresh_session_identity():
                return _login_redirect()
            role = session["user"]["role"]
            if role not in allowed and not (ROLE_INHERITANCE.get(role, frozenset()) & allowed):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


def require_login(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not _refresh_session_identity():
            return _login_redirect()
        return view(*args, **kwargs)
    return wrapped
