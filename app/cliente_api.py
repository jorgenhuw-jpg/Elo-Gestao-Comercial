"""API para clientes do PWA de pedidos.

Endpoints usados pelo aplicativo web progressivo do cliente:
- cadastro, login, listagem de lojas habilitadas, catalogo de produtos
- criacao e consulta de pedidos
"""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime
from flask import Blueprint, abort, jsonify, request, session, current_app
from werkzeug.security import check_password_hash, generate_password_hash

from .db import master_db, tenant_path, write_audit, _connect
from .services.accounts import valid_password, valid_email
from .services.clients import normalize_document
from .services import totp
from .services.money import cents
from .services.payment_gateways import (
    GatewayError, PROVIDERS, create_checkout, decrypt_credentials, fetch_payment,
    is_approved, is_rejected,
)

cliente_api_bp = Blueprint("cliente_api", __name__, url_prefix="/api/cliente")

# Bloqueio de login do cliente: 5 tentativas em 10 minutos -> bloqueio 15 min
CLIENT_LOGIN_WINDOW_SECONDS = 10 * 60
CLIENT_LOGIN_BLOCK_SECONDS = 15 * 60
MAX_CLIENT_LOGIN_ATTEMPTS = 5
_client_rate_lock = threading.Lock()
_client_rate_buckets = {}


def _client_rate_limit(key, limit, window):
    now = time.time()
    with _client_rate_lock:
        if len(_client_rate_buckets) > 5000:
            for stale in [k for k, v in _client_rate_buckets.items()
                          if now - v[0] > window]:
                _client_rate_buckets.pop(stale, None)
        started, count = _client_rate_buckets.get(key, (now, 0))
        if now - started > window:
            started, count = now, 0
        if count >= limit:
            return True
        _client_rate_buckets[key] = (started, count + 1)
        return False


def _client_identity_key(kind, value):
    secret = current_app.config["SECRET_KEY"]
    secret = secret.encode("utf-8") if isinstance(secret, str) else secret
    identity = f"{kind}:{value}".encode("utf-8", "replace")
    return hmac.new(secret, identity, hashlib.sha256).hexdigest()


def _client_blocked(identity_key, now):
    row = master_db().execute(
        "SELECT blocked_until FROM client_login_attempts WHERE identity_key=?",
        (identity_key,),
    ).fetchone()
    return bool(row and row["blocked_until"] and row["blocked_until"] > now)


def _record_client_login_failure(identity_key, now,
                                 max_attempts=MAX_CLIENT_LOGIN_ATTEMPTS):
    db = master_db()
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT attempts, window_started FROM client_login_attempts "
        "WHERE identity_key=?", (identity_key,)
    ).fetchone()
    if not row or now - row["window_started"] >= CLIENT_LOGIN_WINDOW_SECONDS:
        attempts, started = 1, now
    else:
        attempts, started = row["attempts"] + 1, row["window_started"]
    blocked_until = now + CLIENT_LOGIN_BLOCK_SECONDS if attempts >= max_attempts else None
    db.execute(
        "INSERT INTO client_login_attempts(identity_key, attempts, window_started, blocked_until) "
        "VALUES(?,?,?,?) ON CONFLICT(identity_key) DO UPDATE SET "
        "attempts=excluded.attempts, window_started=excluded.window_started, "
        "blocked_until=excluded.blocked_until",
        (identity_key, attempts, started, blocked_until),
    )
    db.execute("DELETE FROM client_login_attempts WHERE window_started<?",
               (now - 86400,))
    db.commit()


def _clear_client_login_attempts(identity_key):
    master_db().execute(
        "DELETE FROM client_login_attempts WHERE identity_key=?", (identity_key,)
    )
    master_db().commit()


def _get_tenant_conn(empresa_id):
    """Retorna conexao SQLite com o banco da empresa (tenant)."""
    row = master_db().execute(
        "SELECT db_key FROM companies WHERE id=? AND active=1", (empresa_id,)
    ).fetchone()
    if not row:
        abort(404, "Empresa nao encontrada.")
    return _connect(tenant_path(row["db_key"]))


GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}


def _verify_google_credential(credential):
    """Valida o ID token do Google e devolve o perfil verificado.

    A importacao e tardia para a aplicacao continuar funcionando mesmo quando a
    dependencia opcional ainda nao foi instalada (o endpoint responde 503).
    """
    client_id = current_app.config.get("GOOGLE_OAUTH_CLIENT_ID", "")
    if not client_id:
        raise RuntimeError("GOOGLE_OAUTH_CLIENT_ID nao configurado.")
    from google.auth.transport import requests as google_requests
    from google.oauth2 import id_token

    info = id_token.verify_oauth2_token(
        credential, google_requests.Request(), client_id,
    )
    if info.get("iss") not in GOOGLE_ISSUERS:
        raise ValueError("Emissor do token invalido.")
    if not info.get("email") or not info.get("email_verified"):
        raise ValueError("E-mail do Google nao verificado.")
    return info


def _require_client_login():
    """Retorna o id do cliente autenticado ou aborta 401."""
    customer_id = session.get("customer_id")
    if not customer_id:
        abort(401, "Necessario fazer login.")
    return customer_id


def _perfil_completo(cpf_cnpj, telefone, endereco_entrega):
    """Indica se o cliente ja preencheu os dados obrigatorios de pedido/entrega."""
    documento = normalize_document(cpf_cnpj or "")
    if len(re.sub(r"\D", "", documento)) not in (11, 14):
        return False
    if len(re.sub(r"\D", "", str(telefone or ""))) < 10:
        return False
    return bool(str(endereco_entrega or "").strip())


def _cliente_publico(row):
    """Serializa os dados publicos do cliente para o PWA."""
    cpf_cnpj = row["cpf_cnpj"] or ""
    telefone = row["telefone"] or ""
    endereco_entrega = row["endereco_entrega"] or ""
    return {
        "id": row["id"],
        "nome": row["nome"],
        "email": row["email"],
        "cpf_cnpj": cpf_cnpj,
        "telefone": telefone,
        "endereco_entrega": endereco_entrega,
        "perfil_completo": _perfil_completo(cpf_cnpj, telefone, endereco_entrega),
    }


@cliente_api_bp.route("/cadastro", methods=["POST"])
def cadastro():
    """Cadastra um novo cliente do PWA."""
    data = request.get_json(silent=True) or {}
    nome = str(data.get("nome", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    senha = str(data.get("senha", ""))
    cpf_cnpj = str(data.get("cpf_cnpj", "")).strip()
    telefone = str(data.get("telefone", "")).strip()
    endereco = str(data.get("endereco_entrega", "")).strip()
    consentido = bool(data.get("lgpd_consent", False))

    if _client_rate_limit("cadastro:" + (request.remote_addr or "unknown"), 30, 3600):
        abort(429, "Muitos cadastros. Aguarde e tente novamente.")

    if not nome or len(nome) < 2 or len(nome) > 150:
        return jsonify({"ok": False, "erro": "Nome invalido."}), 400
    try:
        email = valid_email(email)
    except ValueError as e:
        return jsonify({"ok": False, "erro": str(e)}), 400
    try:
        valid_password(senha, email)
    except ValueError as e:
        return jsonify({"ok": False, "erro": str(e)}), 400
    cpf_cnpj = normalize_document(cpf_cnpj) if cpf_cnpj else ""
    if cpf_cnpj and len(cpf_cnpj) not in (11, 14):
        return jsonify({"ok": False, "erro": "CPF/CNPJ invalido."}), 400
    if len(telefone) > 30:
        return jsonify({"ok": False, "erro": "Telefone invalido."}), 400
    if len(endereco) > 300:
        return jsonify({"ok": False, "erro": "Endereço muito longo."}), 400
    if not consentido:
        return jsonify({"ok": False,
                        "erro": "Aceite os termos de uso e privacidade para continuar."}), 400

    # Verifica se empresa existe e tem PWA ativo (se fornecido db_key)
    db_key = str(data.get("db_key", "")).strip()
    empresa_id = None
    if db_key:
        row = master_db().execute(
            "SELECT id, pwa_pedidos_ativo FROM companies WHERE db_key=? AND active=1",
            (db_key,),
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "erro": "Loja nao encontrada ou inativa."}), 404
        if not row["pwa_pedidos_ativo"]:
            return jsonify({"ok": False,
                            "erro": "Esta loja nao habilitou pedidos pelo app."}), 403
        empresa_id = row["id"]

    senha_hash = generate_password_hash(senha)
    consentido_em = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db = master_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT id FROM clientes_pwa WHERE email=?", (email,)).fetchone():
            return jsonify({"ok": False, "erro": "E-mail ja cadastrado."}), 409
        if cpf_cnpj and db.execute(
                "SELECT id FROM clientes_pwa WHERE cpf_cnpj=?", (cpf_cnpj,)).fetchone():
            return jsonify({"ok": False, "erro": "CPF/CNPJ ja cadastrado."}), 409
        db.execute(
            "INSERT INTO clientes_pwa(nome,email,senha_hash,cpf_cnpj,telefone,"
            "endereco_entrega,empresa_id,lgpd_consent,lgpd_consent_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (nome, email, senha_hash, cpf_cnpj, telefone, endereco, empresa_id,
             1, consentido_em),
        )
        db.commit()
        write_audit(None, empresa_id, "PWA_CADASTRO_CLIENTE",
                    f"email={email}; empresa={empresa_id}; lgpd=1")
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"ok": False, "erro": "E-mail ou CPF/CNPJ ja cadastrado."}), 409
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao cadastrar cliente PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel cadastrar."}), 500
    return jsonify({
        "ok": True, "mensagem": "Cadastro realizado com sucesso.", "email": email,
    }), 201


@cliente_api_bp.route("/login", methods=["POST"])
def login():
    """Autentica o cliente do PWA."""
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    senha = str(data.get("senha", ""))
    now = time.time()
    account_key = _client_identity_key("account", email)
    ip_key = _client_identity_key("ip", request.remote_addr or "unknown")

    if _client_blocked(account_key, now) or _client_blocked(ip_key, now):
        abort(429, "Muitas tentativas. Aguarde e tente novamente.")

    row = master_db().execute(
        "SELECT id, nome, email, senha_hash, ativo, empresa_id, cpf_cnpj, "
        "telefone, endereco_entrega FROM clientes_pwa WHERE email=?",
        (email,),
    ).fetchone()

    if not row or not row["ativo"]:
        _record_client_login_failure(account_key, now)
        _record_client_login_failure(ip_key, now, max_attempts=50)
        return jsonify({"ok": False, "erro": "E-mail ou senha invalidos."}), 401

    if not check_password_hash(row["senha_hash"], senha):
        _record_client_login_failure(account_key, now)
        _record_client_login_failure(ip_key, now, max_attempts=50)
        return jsonify({"ok": False, "erro": "E-mail ou senha invalidos."}), 401

    _clear_client_login_attempts(account_key)
    _clear_client_login_attempts(ip_key)
    session["customer_id"] = row["id"]
    session["customer_name"] = row["nome"]
    session["customer_email"] = row["email"]
    session["customer_empresa_id"] = row["empresa_id"]
    session.permanent = True
    write_audit(row["id"], row["empresa_id"], "PWA_LOGIN", "Cliente fez login no app.")
    return jsonify({"ok": True, "cliente": _cliente_publico(row)})


@cliente_api_bp.route("/google", methods=["POST"])
def login_google():
    """Autentica (ou cria) o cliente do PWA via Google Identity Services."""
    if not current_app.config.get("GOOGLE_OAUTH_CLIENT_ID"):
        return jsonify({"ok": False, "erro": "Login com Google nao configurado."}), 503

    data = request.get_json(silent=True) or {}
    credential = str(data.get("credential", "")).strip()
    if not credential or len(credential) > 8192:
        return jsonify({"ok": False, "erro": "Credencial do Google ausente."}), 400

    now = time.time()
    ip_key = _client_identity_key("ip", request.remote_addr or "unknown")
    if _client_blocked(ip_key, now) or _client_rate_limit(
            "google:" + (request.remote_addr or "unknown"), 30, 60):
        abort(429, "Muitas tentativas. Aguarde e tente novamente.")

    try:
        info = _verify_google_credential(credential)
    except ModuleNotFoundError:
        current_app.logger.exception("Dependencia google-auth ausente.")
        return jsonify({"ok": False, "erro": "Login com Google indisponivel."}), 503
    except Exception:
        current_app.logger.warning("Falha ao validar credencial Google.", exc_info=True)
        _record_client_login_failure(ip_key, now, max_attempts=50)
        return jsonify({"ok": False, "erro": "Nao foi possivel validar o login Google."}), 401

    try:
        email = valid_email(str(info.get("email", "")))
    except ValueError:
        return jsonify({"ok": False, "erro": "E-mail do Google invalido."}), 400
    sub = str(info.get("sub", "")).strip()
    if not sub:
        return jsonify({"ok": False, "erro": "Credencial do Google invalida."}), 401
    nome = str(info.get("name") or email.split("@")[0]).strip()[:150] or "Cliente"

    # Loja opcional, com a mesma regra do cadastro tradicional.
    db_key = str(data.get("db_key", "")).strip()
    empresa_id = None
    if db_key:
        company = master_db().execute(
            "SELECT id, pwa_pedidos_ativo FROM companies WHERE db_key=? AND active=1",
            (db_key,),
        ).fetchone()
        if not company or not company["pwa_pedidos_ativo"]:
            return jsonify({"ok": False,
                            "erro": "Loja nao encontrada ou nao habilitada para pedidos."}), 403
        empresa_id = company["id"]

    db = master_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT id, nome, email, ativo, empresa_id, google_sub, cpf_cnpj, "
            "telefone, endereco_entrega FROM clientes_pwa WHERE email=?",
            (email,),
        ).fetchone()
        if row and not row["ativo"]:
            db.rollback()
            return jsonify({"ok": False, "erro": "Conta desativada."}), 403
        if row and row["google_sub"] and row["google_sub"] != sub:
            db.rollback()
            return jsonify({"ok": False,
                            "erro": "Esta conta ja esta vinculada a outro login Google."}), 409
        if not row:
            db.execute(
                "INSERT INTO clientes_pwa(nome,email,senha_hash,google_sub,empresa_id) "
                "VALUES(?,?,?,?,?)",
                (nome, email, generate_password_hash(secrets.token_urlsafe(48)),
                 sub, empresa_id),
            )
            row = db.execute(
                "SELECT id, nome, email, ativo, empresa_id, google_sub, cpf_cnpj, "
                "telefone, endereco_entrega FROM clientes_pwa WHERE email=?",
                (email,),
            ).fetchone()
            action = "PWA_CADASTRO_GOOGLE"
        else:
            if not row["google_sub"]:
                db.execute("UPDATE clientes_pwa SET google_sub=? WHERE id=?",
                           (sub, row["id"]))
            action = "PWA_LOGIN_GOOGLE"
        db.commit()
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha no login Google do cliente PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel concluir o login."}), 500

    _clear_client_login_attempts(ip_key)
    session["customer_id"] = row["id"]
    session["customer_name"] = row["nome"]
    session["customer_email"] = row["email"]
    session["customer_empresa_id"] = row["empresa_id"]
    session.permanent = True
    write_audit(row["id"], row["empresa_id"], action,
                f"email={row['email']}; metodo=google")
    return jsonify({"ok": True, "cliente": _cliente_publico(row)})


@cliente_api_bp.route("/logout", methods=["POST"])
def logout():
    """Encerra a sessao do cliente (apenas chaves do cliente, nao afeta o gestor)."""
    customer_id = session.pop("customer_id", None)
    empresa_id = session.pop("customer_empresa_id", None)
    session.pop("customer_name", None)
    session.pop("customer_email", None)
    if customer_id:
        write_audit(customer_id, empresa_id, "PWA_LOGOUT", "Cliente encerrou sessao.")
    return jsonify({"ok": True})


@cliente_api_bp.route("/perfil", methods=["GET"])
def obter_perfil():
    """Retorna os dados do cliente autenticado para a tela de perfil."""
    customer_id = _require_client_login()
    row = master_db().execute(
        "SELECT id, nome, email, cpf_cnpj, telefone, endereco_entrega, "
        "empresa_id, ativo FROM clientes_pwa WHERE id=?",
        (customer_id,),
    ).fetchone()
    if not row or not row["ativo"]:
        abort(401, "Necessario fazer login.")
    return jsonify({"ok": True, "cliente": _cliente_publico(row)})


@cliente_api_bp.route("/perfil", methods=["PUT", "POST"])
def atualizar_perfil():
    """Atualiza CPF/CNPJ, telefone e endereco de entrega do cliente."""
    customer_id = _require_client_login()
    data = request.get_json(silent=True) or {}
    cpf_cnpj_raw = str(data.get("cpf_cnpj", "")).strip()
    telefone = str(data.get("telefone", "")).strip()
    endereco = str(data.get("endereco_entrega", "")).strip()

    cpf_cnpj = normalize_document(cpf_cnpj_raw) if cpf_cnpj_raw else ""
    if cpf_cnpj and len(cpf_cnpj) not in (11, 14):
        return jsonify({"ok": False, "erro": "CPF/CNPJ invalido."}), 400
    if len(telefone) > 30:
        return jsonify({"ok": False, "erro": "Telefone invalido."}), 400
    if len(endereco) > 300:
        return jsonify({"ok": False, "erro": "Endereco muito longo."}), 400

    db = master_db()
    row = db.execute(
        "SELECT id, nome, email, empresa_id, ativo FROM clientes_pwa WHERE id=?",
        (customer_id,),
    ).fetchone()
    if not row or not row["ativo"]:
        abort(401, "Necessario fazer login.")
    if cpf_cnpj and db.execute(
            "SELECT id FROM clientes_pwa WHERE cpf_cnpj=? AND id<>?",
            (cpf_cnpj, customer_id)).fetchone():
        return jsonify({"ok": False, "erro": "CPF/CNPJ ja cadastrado."}), 409
    try:
        db.execute(
            "UPDATE clientes_pwa SET cpf_cnpj=?, telefone=?, endereco_entrega=? "
            "WHERE id=?",
            (cpf_cnpj, telefone, endereco, customer_id),
        )
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"ok": False, "erro": "CPF/CNPJ ja cadastrado."}), 409
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao atualizar perfil do cliente PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel salvar."}), 500

    write_audit(customer_id, row["empresa_id"], "PWA_PERFIL_ATUALIZADO",
                "Dados de perfil atualizados pelo cliente.")
    return jsonify({"ok": True, "cliente": {
        "id": row["id"], "nome": row["nome"], "email": row["email"],
        "cpf_cnpj": cpf_cnpj, "telefone": telefone,
        "endereco_entrega": endereco,
        "perfil_completo": _perfil_completo(cpf_cnpj, telefone, endereco),
    }})


@cliente_api_bp.route("/lojas", methods=["GET"])
def lojas():
    """Lista lojas com PWA habilitado."""
    rows = master_db().execute(
        "SELECT id, name, document, db_key FROM companies "
        "WHERE active=1 AND pwa_pedidos_ativo=1 ORDER BY name"
    ).fetchall()
    return jsonify({"ok": True, "lojas": [
        {"id": r["id"], "nome": r["name"], "documento": r["document"],
         "db_key": r["db_key"]} for r in rows
    ]})


@cliente_api_bp.route("/empresa", methods=["POST"])
def definir_empresa():
    """Define a loja atual do cliente (link de divulgacao de cada loja).

    Permite trocar a loja: o valor fica gravado em ``clientes_pwa.empresa_id``
    e passa a ser usada no proximo login e nos pedidos.
    """
    customer_id = _require_client_login()
    data = request.get_json(silent=True) or {}
    db_key = str(data.get("db_key", "")).strip()
    empresa_id = data.get("empresa_id")
    try:
        empresa_id = int(empresa_id) if empresa_id not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "erro": "Loja invalida."}), 400
    if not db_key and not empresa_id:
        return jsonify({"ok": False, "erro": "Informe a loja."}), 400

    if db_key:
        row = master_db().execute(
            "SELECT id, name, db_key, pwa_pedidos_ativo FROM companies "
            "WHERE db_key=? AND active=1",
            (db_key,),
        ).fetchone()
    else:
        row = master_db().execute(
            "SELECT id, name, db_key, pwa_pedidos_ativo FROM companies "
            "WHERE id=? AND active=1",
            (empresa_id,),
        ).fetchone()
    if not row or not row["pwa_pedidos_ativo"]:
        return jsonify({"ok": False,
                        "erro": "Loja nao encontrada ou nao habilitada para pedidos."}), 404

    try:
        master_db().execute(
            "UPDATE clientes_pwa SET empresa_id=? WHERE id=?",
            (row["id"], customer_id),
        )
        master_db().commit()
    except sqlite3.Error:
        master_db().rollback()
        current_app.logger.exception("Falha ao vincular a loja do cliente PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel selecionar a loja."}), 500
    # A sessao passa a apontar para a loja escolhida (pedidos e catalogo).
    session["customer_empresa_id"] = row["id"]
    write_audit(customer_id, row["id"], "PWA_EMPRESA_SELECIONADA",
                f"loja={row['db_key']}")
    return jsonify({"ok": True, "loja": {
        "id": row["id"], "nome": row["name"], "db_key": row["db_key"],
    }})


def _parse_opcoes(raw):
    """Lê o snapshot de complementos salvo no item do pedido."""
    try:
        dados = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(dados, list):
        return []
    return [item for item in dados if isinstance(item, dict)]


def _validar_opcoes(db, produto_id, opcoes):
    """Valida os complementos escolhidos e devolve o snapshot para o pedido.

    Os preços não entram aqui: os complementos são apenas observações de
    preparo. O servidor valida os ids e as regras do grupo, nunca aceitando
    nomes ou valores enviados pelo navegador.
    """
    if opcoes is None:
        opcoes = []
    if not isinstance(opcoes, list):
        raise ValueError("Opções inválidas.")
    ids = []
    for escolha in opcoes:
        if isinstance(escolha, dict):
            escolha = escolha.get("id")
        try:
            ids.append(int(escolha))
        except (TypeError, ValueError):
            raise ValueError("Opção inválida.")
    if len(set(ids)) != len(ids):
        raise ValueError("Não selecione a mesma opção duas vezes.")

    grupos = db.execute(
        "SELECT * FROM product_option_groups WHERE product_id=? AND active=1 ORDER BY id",
        (produto_id,),
    ).fetchall()
    if not ids:
        obrigatorio = next((g for g in grupos if g["required"]), None)
        if obrigatorio:
            raise ValueError(f"Selecione uma opção em {obrigatorio['name']}.")
        return []

    marcadores = ",".join("?" for _ in ids)
    encontradas = db.execute(
        "SELECT o.id, o.name, o.group_id, g.name AS group_name, g.required, "
        "g.min_options, g.max_options FROM product_options o "
        "JOIN product_option_groups g ON g.id=o.group_id "
        f"WHERE o.id IN ({marcadores}) AND o.active=1 AND g.active=1 AND g.product_id=?",
        (*ids, produto_id),
    ).fetchall()
    if len(encontradas) != len(ids):
        raise ValueError("Uma opção escolhida não está disponível para este produto.")

    por_grupo = {}
    for opcao in encontradas:
        por_grupo.setdefault(opcao["group_id"], []).append(opcao)
    for grupo in grupos:
        escolhidas = por_grupo.get(grupo["id"], [])
        minimo = max(grupo["min_options"], 1 if grupo["required"] else 0)
        if len(escolhidas) < minimo:
            raise ValueError(
                f"Selecione pelo menos {minimo} opção(ões) em {grupo['name']}."
            )
        if grupo["max_options"] and len(escolhidas) > grupo["max_options"]:
            raise ValueError(
                f"Selecione no máximo {grupo['max_options']} opção(ões) em {grupo['name']}."
            )
    return [
        {"id": o["id"], "grupo": o["group_name"], "nome": o["name"]}
        for o in encontradas
    ]


@cliente_api_bp.route("/produtos", methods=["GET"])
def produtos():
    """Lista produtos ativos de uma loja habilitada para PWA."""
    empresa_id = request.args.get("empresa_id", type=int)
    if not empresa_id:
        return jsonify({"ok": False, "erro": "empresa_id e necessario."}), 400
    row = master_db().execute(
        "SELECT id, db_key FROM companies WHERE id=? AND active=1 "
        "AND pwa_pedidos_ativo=1", (empresa_id,)
    ).fetchone()
    if not row:
        abort(404, "Loja nao encontrada ou nao habilitada para PWA.")
    db = _get_tenant_conn(empresa_id)
    try:
        # Produtos sem estoque ficam ocultos e a quantidade exata não é exposta.
        itens = db.execute(
            "SELECT id, sku, name, category, price_cents, image_path FROM products "
            "WHERE active=1 AND stock>0 ORDER BY category, name",
        ).fetchall()
        resultado = []
        for produto in itens:
            grupos = db.execute(
                "SELECT id, name, required, min_options, max_options "
                "FROM product_option_groups WHERE product_id=? AND active=1 ORDER BY id",
                (produto["id"],),
            ).fetchall()
            opcoes = []
            for grupo in grupos:
                filhos = db.execute(
                    "SELECT id, name FROM product_options "
                    "WHERE group_id=? AND active=1 ORDER BY id",
                    (grupo["id"],),
                ).fetchall()
                opcoes.append({
                    "id": grupo["id"], "nome": grupo["name"],
                    "obrigatorio": bool(grupo["required"]),
                    "min": grupo["min_options"], "max": grupo["max_options"],
                    "itens": [{"id": o["id"], "nome": o["name"]} for o in filhos],
                })
            imagem = produto["image_path"] or ""
            resultado.append({
                "id": produto["id"], "sku": produto["sku"], "nome": produto["name"],
                "categoria": produto["category"], "preco_cents": produto["price_cents"],
                "imagem_url": f"/produtos-imagens/{row['db_key']}/{imagem}" if imagem else "",
                "opcoes": opcoes,
            })
    finally:
        db.close()
    return jsonify({"ok": True, "produtos": resultado})


def _montar_linhas_pedido(db, itens):
    if not itens or not isinstance(itens, list):
        raise ValueError("Informe ao menos um item.")
    linhas = []
    total_cents = 0
    for item in itens:
        produto_id = int(item["produto_id"])
        qty = int(item["qty"])
        if qty <= 0:
            raise ValueError("Quantidade invalida.")
        produto = db.execute(
            "SELECT id, name, price_cents, stock FROM products "
            "WHERE id=? AND active=1", (produto_id,)).fetchone()
        if not produto:
            raise ValueError(f"Produto {produto_id} nao encontrado.")
        if produto["stock"] < qty:
            raise ValueError(f"Estoque insuficiente para {produto['name']}.")
        opcoes = _validar_opcoes(db, produto_id, item.get("opcoes"))
        line_total = produto["price_cents"] * qty
        total_cents += line_total
        linhas.append((produto_id, produto["name"], qty,
                       produto["price_cents"], line_total,
                       json.dumps(opcoes, ensure_ascii=False)))
    if total_cents <= 0:
        raise ValueError("O total do pedido deve ser maior que zero.")
    return linhas, total_cents


@cliente_api_bp.route("/pedidos", methods=["POST"])
def criar_pedido():
    """Cria um novo pedido do cliente via PWA."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    cliente_row = master_db().execute(
        "SELECT nome, cpf_cnpj, telefone, endereco_entrega FROM clientes_pwa WHERE id=?",
        (customer_id,),
    ).fetchone()
    if not cliente_row or not _perfil_completo(
            cliente_row["cpf_cnpj"], cliente_row["telefone"],
            cliente_row["endereco_entrega"]):
        return jsonify({
            "ok": False,
            "erro": "Complete seu cadastro (CPF/CNPJ, telefone e endereco de entrega) antes de finalizar o pedido.",
            "codigo": "CADASTRO_INCOMPLETO",
        }), 403

    data = request.get_json(silent=True) or {}
    itens = data.get("itens", [])
    forma_pagamento = str(data.get("forma_pagamento_prevista", "")).strip()
    observacoes = str(data.get("observacoes", "")).strip()
    cupom_codigo = str(data.get("cupom_codigo", "")).strip().upper()
    cupom_desconto_cents = int(data.get("cupom_desconto_cents", 0) or 0)

    # Tipo de consumo: LOJA (cliente consume no local) ou ENTREGA (padrão,
    # mantém compatibilidade com pedidos feitos por versões antigas do PWA).
    tipo_consumo = str(data.get("tipo_consumo", "ENTREGA")).strip().upper()
    if tipo_consumo not in ("LOJA", "ENTREGA"):
        return jsonify({"ok": False, "erro": "Tipo de consumo invalido."}), 400

    cliente_nome = str(data.get("cliente_nome", "")).strip() or (cliente_row["nome"] or "")
    cliente_telefone = str(data.get("cliente_telefone", "")).strip() or (cliente_row["telefone"] or "")
    endereco = str(data.get("endereco_entrega", "")).strip() if tipo_consumo == "ENTREGA" else ""
    if tipo_consumo == "ENTREGA" and not endereco:
        endereco = cliente_row["endereco_entrega"] or ""

    if not cliente_nome:
        return jsonify({"ok": False, "erro": "Informe o nome do cliente."}), 400
    if tipo_consumo == "ENTREGA" and not cliente_telefone:
        return jsonify({"ok": False, "erro": "Informe o telefone do cliente."}), 400
    if tipo_consumo == "ENTREGA" and not endereco:
        return jsonify({"ok": False, "erro": "Informe o endereço de entrega."}), 400

    if forma_pagamento not in ("DINHEIRO", "PIX", "CARTAO", "DEBITO", "CREDITO"):
        return jsonify({"ok": False, "erro": "Forma de pagamento invalida."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        try:
            linhas, total_cents = _montar_linhas_pedido(db, itens)
        except ValueError as e:
            db.rollback()
            return jsonify({"ok": False, "erro": str(e)}), 400

        # Aplica desconto do cupom (se houver)
        if cupom_desconto_cents > 0:
            total_cents = max(0, total_cents - cupom_desconto_cents)
        if total_cents <= 0:
            db.rollback()
            return jsonify({"ok": False, "erro": "O total do pedido deve ser maior que zero."}), 400

        codigo = "PWA" + secrets.token_hex(6).upper()
        cur = db.execute(
            "INSERT INTO pedidos_pwa(codigo, cliente_id, status, total_cents,"
            " forma_pagamento_prevista, endereco_entrega, observacoes,"
            " tipo_consumo, cliente_nome, cliente_telefone)"
            " VALUES(?,?,'PENDENTE',?,?,?,?,?,?,?)",
            (codigo, customer_id, total_cents, forma_pagamento, endereco, observacoes,
             tipo_consumo, cliente_nome, cliente_telefone),
        )
        pedido_id = cur.lastrowid
        db.executemany(
            "INSERT INTO itens_pedido_pwa(pedido_id, produto_id, produto_nome, qty,"
            " preco_unitario_cents, linha_total_cents, opcoes_json) "
            "VALUES(?,?,?,?,?,?,?)",
            [(pedido_id, p[0], p[1], p[2], p[3], p[4], p[5]) for p in linhas],
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_PEDIDO_CRIADO",
                    f"codigo={codigo}; total={total_cents}")
    except ValueError as e:
        db.rollback()
        return jsonify({"ok": False, "erro": str(e)}), 400
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao criar pedido PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel criar o pedido."}), 500
    finally:
        db.close()
    return jsonify({"ok": True, "pedido": {
        "id": pedido_id, "codigo": codigo, "status": "PENDENTE",
        "total_cents": total_cents, "tipo_consumo": tipo_consumo,
    }}), 201


@cliente_api_bp.route("/pedidos", methods=["GET"])
def listar_pedidos():
    """Lista pedidos do cliente autenticado."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")
    db = _get_tenant_conn(empresa_id)
    try:
        rows = db.execute(
            "SELECT p.id, p.codigo, p.status, p.total_cents, p.forma_pagamento_prevista,"
            " p.tipo_consumo, p.criado_em, p.atualizado_em, "
            "a.estrelas AS avaliacao_estrelas "
            "FROM pedidos_pwa p "
            "LEFT JOIN avaliacoes_pedido a ON a.pedido_id=p.id AND a.cliente_id=? "
            "WHERE p.cliente_id=? ORDER BY p.criado_em DESC",
            (customer_id, customer_id),
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "pedidos": [
        {"id": r["id"], "codigo": r["codigo"], "status": r["status"],
         "total_cents": r["total_cents"],
         "forma_pagamento_prevista": r["forma_pagamento_prevista"],
         "tipo_consumo": r["tipo_consumo"] or "ENTREGA",
         "criado_em": r["criado_em"],
          "atualizado_em": r["atualizado_em"] or r["criado_em"],
          "avaliacao": (
            {"estrelas": r["avaliacao_estrelas"]} if r["avaliacao_estrelas"] is not None else None
          )
        } for r in rows
    ]})


@cliente_api_bp.route("/pedidos/<int:pedido_id>", methods=["GET"])
def detalhe_pedido(pedido_id):
    """Retorna detalhes de um pedido do cliente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")
    db = _get_tenant_conn(empresa_id)
    try:
        pedido = db.execute(
            "SELECT * FROM pedidos_pwa WHERE id=? AND cliente_id=?",
            (pedido_id, customer_id),
        ).fetchone()
        if not pedido:
            abort(404, "Pedido nao encontrado.")
        itens = db.execute(
            "SELECT produto_id, produto_nome, qty, preco_unitario_cents, linha_total_cents, "
            "opcoes_json FROM itens_pedido_pwa WHERE pedido_id=? ORDER BY id",
            (pedido_id,),
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "pedido": {
        "id": pedido["id"], "codigo": pedido["codigo"], "status": pedido["status"],
        "total_cents": pedido["total_cents"],
        "forma_pagamento_prevista": pedido["forma_pagamento_prevista"],
        "tipo_consumo": pedido["tipo_consumo"] or "ENTREGA",
        "cliente_nome": pedido["cliente_nome"] or "",
        "cliente_telefone": pedido["cliente_telefone"] or "",
        "endereco_entrega": pedido["endereco_entrega"],
        "observacoes": pedido["observacoes"],
        "criado_em": pedido["criado_em"],
        "itens": [
            {"produto_id": i["produto_id"],
             "produto": i["produto_nome"], "qty": i["qty"],
             "preco_unitario_cents": i["preco_unitario_cents"],
             "linha_total_cents": i["linha_total_cents"],
             "opcoes": _parse_opcoes(i["opcoes_json"])} for i in itens
        ],
    }})


@cliente_api_bp.route("/providers", methods=["GET"])
def providers():
    """Lista provedores de pagamento habilitados para a empresa do cliente."""
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")
    db = _get_tenant_conn(empresa_id)
    try:
        rows = db.execute(
            "SELECT provider,enabled FROM payment_provider_configs WHERE enabled=1 "
            "ORDER BY provider"
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "providers": [r["provider"] for r in rows]})


@cliente_api_bp.route("/pedidos/<int:pedido_id>/pagamento", methods=["POST"])
def iniciar_pagamento(pedido_id):
    """Inicia um pagamento online antecipado para um pedido pendente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    provider = str(data.get("provider", "")).upper()
    method = str(data.get("method", "PIX")).upper()

    if provider not in PROVIDERS:
        return jsonify({"ok": False, "erro": "Provedor de pagamento invalido."}), 400
    if method not in {"PIX", "CREDITO"}:
        return jsonify({"ok": False, "erro": "Escolha Pix ou credito a vista."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, codigo, status, total_cents, forma_pagamento_prevista "
            "FROM pedidos_pwa WHERE id=? AND cliente_id=?", (pedido_id, customer_id)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404, "Pedido nao encontrado.")
        if pedido["status"] != "PENDENTE":
            db.rollback()
            return jsonify({"ok": False, "erro": "Pedido nao esta mais pendente."}), 400

        # Verifica se o provedor esta configurado e habilitado
        config = db.execute(
            "SELECT credentials_ciphertext FROM payment_provider_configs "
            "WHERE provider=? AND enabled=1", (provider,)
        ).fetchone()
        if not config:
            db.rollback()
            return jsonify({"ok": False, "erro": "Provedor nao configurado para esta loja."}), 400

        credentials = decrypt_credentials(config["credentials_ciphertext"])

        # URLs de callback (mesmo dominio do PWA)
        base_url = request.url_root.rstrip("/")
        webhook_url = f"{base_url}/payments/webhook/{empresa_id}/{provider.lower()}"
        return_url = f"{base_url}/pwa/pagamento-sucesso.html?pedido={pedido['codigo']}"

        created = create_checkout(
            provider, credentials, f"PWA-{pedido['codigo']}",
            pedido["total_cents"], method,
            f"Pedido {pedido['codigo']} - Plift Sys",
            webhook_url, return_url,
        )

        if not created.get("external_id") or not created.get("url"):
            db.rollback()
            raise GatewayError("O provedor nao retornou um link de pagamento valido.")

        db.execute(
            "UPDATE pedidos_pwa SET forma_pagamento_prevista=?, payment_provider=?, payment_external_id=?, payment_status='PENDING', atualizado_em=? "
            "WHERE id=?",
            (method, provider, created.get("external_id", ""), datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_PAGAMENTO_INICIADO",
                    f"pedido={pedido_id}; provedor={provider}; metodo={method}")
    except GatewayError as exc:
        db.rollback()
        return jsonify({"ok": False, "erro": str(exc)}), 400
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao iniciar pagamento PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel iniciar o pagamento."}), 500
    finally:
        db.close()

    return jsonify({"ok": True, "pagamento": {
        "pedido_id": pedido["id"],
        "codigo": pedido["codigo"],
        "provedor": provider,
        "metodo": method,
        "url": created["url"],
        "external_id": created.get("external_id", ""),
        "pix": created.get("pix", ""),
    }})


@cliente_api_bp.route("/pedidos/<int:pedido_id>/cancelar", methods=["POST"])
def cancelar_pedido_cliente(pedido_id):
    """Cliente cancela o próprio pedido enquanto ainda está pendente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")
    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status FROM pedidos_pwa WHERE id=? AND cliente_id=?",
            (pedido_id, customer_id),
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404, "Pedido nao encontrado.")
        if pedido["status"] != "PENDENTE":
            db.rollback()
            return jsonify({
                "ok": False,
                "erro": "Apenas pedidos ainda não aceitos podem ser cancelados pelo app. Fale com a loja."
            }), 400
        db.execute(
            "UPDATE pedidos_pwa SET status='CANCELADO', atualizado_em=? WHERE id=? AND status='PENDENTE'",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_PEDIDO_CANCELADO_CLIENTE",
                    f"pedido={pedido_id}")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao cancelar pedido PWA pelo cliente.")
        return jsonify({"ok": False, "erro": "Nao foi possivel cancelar o pedido."}), 500
    finally:
        db.close()
    return jsonify({"ok": True})


@cliente_api_bp.route("/pedidos/<int:pedido_id>", methods=["PUT"])
def atualizar_pedido_cliente(pedido_id):
    """Cliente altera o próprio pedido enquanto ainda está pendente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    cliente_row = master_db().execute(
        "SELECT nome, cpf_cnpj, telefone, endereco_entrega FROM clientes_pwa WHERE id=?",
        (customer_id,),
    ).fetchone()
    if not cliente_row:
        abort(401, "Necessario fazer login.")

    data = request.get_json(silent=True) or {}
    itens = data.get("itens", [])
    forma_pagamento = str(data.get("forma_pagamento_prevista", "")).strip()
    observacoes = str(data.get("observacoes", "")).strip()
    cupom_codigo = str(data.get("cupom_codigo", "")).strip().upper()
    cupom_desconto_cents = int(data.get("cupom_desconto_cents", 0) or 0)
    tipo_consumo = str(data.get("tipo_consumo", "ENTREGA")).strip().upper()
    if tipo_consumo not in ("LOJA", "ENTREGA"):
        return jsonify({"ok": False, "erro": "Tipo de consumo invalido."}), 400
    cliente_nome = str(data.get("cliente_nome", "")).strip() or (cliente_row["nome"] or "")
    cliente_telefone = str(data.get("cliente_telefone", "")).strip() or (cliente_row["telefone"] or "")
    endereco = str(data.get("endereco_entrega", "")).strip() if tipo_consumo == "ENTREGA" else ""
    if tipo_consumo == "ENTREGA" and not endereco:
        endereco = cliente_row["endereco_entrega"] or ""
    if not cliente_nome:
        return jsonify({"ok": False, "erro": "Informe o nome do cliente."}), 400
    if tipo_consumo == "ENTREGA" and not cliente_telefone:
        return jsonify({"ok": False, "erro": "Informe o telefone do cliente."}), 400
    if tipo_consumo == "ENTREGA" and not endereco:
        return jsonify({"ok": False, "erro": "Informe o endereço de entrega."}), 400
    if forma_pagamento not in ("DINHEIRO", "PIX", "CARTAO", "DEBITO", "CREDITO"):
        return jsonify({"ok": False, "erro": "Forma de pagamento invalida."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status, codigo FROM pedidos_pwa WHERE id=? AND cliente_id=?",
            (pedido_id, customer_id),
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404, "Pedido nao encontrado.")
        if pedido["status"] != "PENDENTE":
            db.rollback()
            return jsonify({
                "ok": False,
                "erro": "Apenas pedidos ainda não aceitos podem ser alterados pelo app."
            }), 400
        try:
            linhas, total_cents = _montar_linhas_pedido(db, itens)
        except ValueError as e:
            db.rollback()
            return jsonify({"ok": False, "erro": str(e)}), 400
        if cupom_desconto_cents > 0:
            total_cents = max(0, total_cents - cupom_desconto_cents)
        if total_cents <= 0:
            db.rollback()
            return jsonify({"ok": False, "erro": "O total do pedido deve ser maior que zero."}), 400

        db.execute(
            "UPDATE pedidos_pwa SET total_cents=?, forma_pagamento_prevista=?, "
            "endereco_entrega=?, observacoes=?, tipo_consumo=?, cliente_nome=?, "
            "cliente_telefone=?, atualizado_em=? WHERE id=? AND status='PENDENTE'",
            (total_cents, forma_pagamento, endereco, observacoes, tipo_consumo,
             cliente_nome, cliente_telefone,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id),
        )
        db.execute("DELETE FROM itens_pedido_pwa WHERE pedido_id=?", (pedido_id,))
        db.executemany(
            "INSERT INTO itens_pedido_pwa(pedido_id, produto_id, produto_nome, qty,"
            " preco_unitario_cents, linha_total_cents, opcoes_json) "
            "VALUES(?,?,?,?,?,?,?)",
            [(pedido_id, p[0], p[1], p[2], p[3], p[4], p[5]) for p in linhas],
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_PEDIDO_ALTERADO_CLIENTE",
                    f"pedido={pedido_id}; codigo={pedido['codigo']}; total={total_cents}")
    except ValueError as e:
        db.rollback()
        return jsonify({"ok": False, "erro": str(e)}), 400
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao alterar pedido PWA pelo cliente.")
        return jsonify({"ok": False, "erro": "Nao foi possivel alterar o pedido."}), 500
    finally:
        db.close()
    return jsonify({"ok": True, "pedido": {"id": pedido_id, "status": "PENDENTE"}})


@cliente_api_bp.route("/pedidos/<int:pedido_id>/status-pagamento", methods=["GET"])
def status_pagamento(pedido_id):
    """Consulta o status de um pagamento online antecipado."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    db = _get_tenant_conn(empresa_id)
    try:
        pedido = db.execute(
            "SELECT id, codigo, status, forma_pagamento_prevista, payment_provider, payment_external_id, payment_status FROM pedidos_pwa "
            "WHERE id=? AND cliente_id=?", (pedido_id, customer_id)
        ).fetchone()
        if not pedido:
            abort(404, "Pedido nao encontrado.")

        pagamento = None
        if pedido["payment_provider"]:
            pagamento = {
                "status": pedido["payment_status"],
                "external_id": pedido["payment_external_id"],
                "provider": pedido["payment_provider"],
            }

    finally:
        db.close()

    return jsonify({"ok": True, "pedido": {
        "id": pedido["id"], "codigo": pedido["codigo"], "status": pedido["status"],
        "pagamento": pagamento,
    }})


@cliente_api_bp.route("/cupons/validar", methods=["POST"])
def validar_cupom():
    """Valida um cupom de desconto para a empresa do cliente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    codigo = str(data.get("codigo", "")).strip().upper()
    if not codigo:
        return jsonify({"ok": False, "erro": "Informe o codigo do cupom."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        cupom = db.execute(
            "SELECT * FROM cupons WHERE codigo=? AND ativo=1", (codigo,)
        ).fetchone()
        if not cupom:
            return jsonify({"ok": False, "erro": "Cupom invalido ou nao encontrado."}), 404

        # Valida periodo
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if cupom["valido_de"] and agora < cupom["valido_de"]:
            return jsonify({"ok": False, "erro": "Cupom ainda nao esta valido."}), 400
        if cupom["valido_ate"] and agora > cupom["valido_ate"]:
            return jsonify({"ok": False, "erro": "Cupom expirado."}), 400

        # Valida uso maximo
        if cupom["uso_atual"] >= cupom["uso_maximo"]:
            return jsonify({"ok": False, "erro": "Cupom esgotado."}), 400

        desconto = 0
        if cupom["tipo"] == "PERCENTUAL":
            desconto = cupom["percentual"]
        else:
            desconto = cupom["valor_cents"]

        return jsonify({"ok": True, "cupom": {
            "codigo": cupom["codigo"],
            "tipo": cupom["tipo"],
            "desconto": desconto,
        }})
    finally:
        db.close()
@cliente_api_bp.route("/pedidos/<int:pedido_id>/avaliacao", methods=["POST"])
def avaliar_pedido(pedido_id):
    """Avalia um pedido entregue com estrelas e comentario."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    estrelas = int(data.get("estrelas", 0))
    comentario = str(data.get("comentario", "")).strip()[:1000]

    if estrelas < 1 or estrelas > 5:
        return jsonify({"ok": False, "erro": "Informe uma avaliacao de 1 a 5 estrelas."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status FROM pedidos_pwa WHERE id=? AND cliente_id=?",
            (pedido_id, customer_id),
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404, "Pedido nao encontrado.")
        if pedido["status"] != "PAGAMENTO_CONFIRMADO":
            db.rollback()
            return jsonify({"ok": False, "erro": "So e possivel avaliar pedidos com pagamento confirmado."}), 400

        db.execute(
            "INSERT INTO avaliacoes_pedido(pedido_id, cliente_id, estrelas, comentario) "
            "VALUES(?,?,?,?)",
            (pedido_id, customer_id, estrelas, comentario),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_AVALIACAO_PEDIDO",
                    f"pedido={pedido_id}; estrelas={estrelas}")
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"ok": False, "erro": "Voce ja avaliou este pedido."}), 409
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao avaliar pedido PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel avaliar o pedido."}), 500
    finally:
        db.close()

    return jsonify({"ok": True, "mensagem": "Avaliacao registrada com sucesso."})


@cliente_api_bp.route("/pedidos/<int:pedido_id>/recomprar", methods=["POST"])
def recomprar_pedido(pedido_id):
    """Replica os itens de um pedido anterior para o carrinho (via resposta JSON)."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    db = _get_tenant_conn(empresa_id)
    try:
        itens = db.execute(
            "SELECT i.produto_id, i.produto_nome, i.qty, i.preco_unitario_cents, "
            "i.opcoes_json FROM itens_pedido_pwa i "
            "JOIN pedidos_pwa p ON p.id=i.pedido_id "
            "WHERE p.id=? AND p.cliente_id=?",
            (pedido_id, customer_id),
        ).fetchall()
    finally:
        db.close()

    if not itens:
        return jsonify({"ok": False, "erro": "Pedido nao possui itens para recompra."}), 400

    return jsonify({"ok": True, "itens": [
        {"produto_id": i["produto_id"], "nome": i["produto_nome"],
         "qty": i["qty"], "preco_unitario_cents": i["preco_unitario_cents"],
         "opcoes": _parse_opcoes(i["opcoes_json"])}
        for i in itens
    ]})



@cliente_api_bp.route("/totp/iniciar", methods=["POST"])
def totp_iniciar():
    """Inicia o cadastro de TOTP para o cliente autenticado."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    db = master_db()
    cliente = db.execute(
        "SELECT id, email, totp_enabled FROM clientes_pwa WHERE id=?", (customer_id,)
    ).fetchone()
    if not cliente:
        abort(404, "Cliente não encontrado.")
    if cliente["totp_enabled"]:
        return jsonify({"ok": False, "erro": "TOTP já está ativo."}), 400

    secret = totp.new_secret()
    session["totp_pending"] = secret
    session["totp_pending_customer"] = customer_id

    uri = totp.provisioning_uri(secret, cliente["email"], issuer="Plift Sys")
    qr_svg = totp.provisioning_qr_svg(secret, cliente["email"], issuer="Plift Sys")

    write_audit(customer_id, empresa_id, "PWA_TOTP_INICIADO", "Cadastro de TOTP iniciado.")
    return jsonify({"ok": True, "qr_svg": qr_svg, "uri": uri, "secret": secret})


@cliente_api_bp.route("/totp/confirmar", methods=["POST"])
def totp_confirmar():
    """Confirma e ativa o TOTP para o cliente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    pending = session.get("totp_pending")
    pending_customer = session.get("totp_pending_customer")
    if not pending or pending_customer != customer_id:
        return jsonify({"ok": False, "erro": "Inicie o cadastro de TOTP primeiro."}), 400

    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    if not totp.verify(pending, code):
        return jsonify({"ok": False, "erro": "Código inválido."}), 400

    codes = [_new_recovery_code() for _ in range(10)]
    hashes = [generate_password_hash(c) for c in codes]
    db = master_db()
    try:
        db.execute(
            "UPDATE clientes_pwa SET totp_secret=?, totp_enabled=1, totp_recovery_hashes=? WHERE id=?",
            (pending, json.dumps(hashes), customer_id),
        )
        db.commit()
        session.pop("totp_pending", None)
        session.pop("totp_pending_customer", None)
        write_audit(customer_id, empresa_id, "PWA_TOTP_ATIVADO", "TOTP ativado para o cliente.")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao ativar TOTP do cliente.")
        return jsonify({"ok": False, "erro": "Não foi possível ativar o TOTP."}), 500

    return jsonify({"ok": True, "recovery_codes": codes})


@cliente_api_bp.route("/totp/desativar", methods=["POST"])
def totp_desativar():
    """Desativa o TOTP do cliente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    code = str(data.get("code", "")).strip()
    if not code:
        return jsonify({"ok": False, "erro": "Informe o código TOTP para desativar."}), 400

    db = master_db()
    cliente = db.execute(
        "SELECT totp_secret, totp_enabled FROM clientes_pwa WHERE id=?", (customer_id,)
    ).fetchone()
    if not cliente or not cliente["totp_enabled"]:
        return jsonify({"ok": False, "erro": "TOTP não está ativo."}), 400

    if not totp.verify(cliente["totp_secret"], code):
        return jsonify({"ok": False, "erro": "Código inválido."}), 400

    try:
        db.execute(
            "UPDATE clientes_pwa SET totp_secret=NULL, totp_enabled=0, totp_recovery_hashes=NULL WHERE id=?",
            (customer_id,),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_TOTP_DESATIVADO", "TOTP desativado para o cliente.")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao desativar TOTP do cliente.")
        return jsonify({"ok": False, "erro": "Não foi possível desativar o TOTP."}), 500

    return jsonify({"ok": True, "mensagem": "TOTP desativado."})


@cliente_api_bp.route("/totp/codes", methods=["GET"])
def totp_codes():
    """Retorna quantos códigos de recuperação restam."""
    customer_id = _require_client_login()
    db = master_db()
    cliente = db.execute(
        "SELECT totp_recovery_hashes FROM clientes_pwa WHERE id=?", (customer_id,)
    ).fetchone()
    if not cliente:
        abort(404, "Cliente não encontrado.")
    remaining = 0
    if cliente["totp_recovery_hashes"]:
        try:
            remaining = len(json.loads(cliente["totp_recovery_hashes"]))
        except Exception:
            remaining = 0
    return jsonify({"ok": True, "recovery_remaining": remaining})


def _new_recovery_code():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(10))
    return raw[:5] + "-" + raw[5:]


@cliente_api_bp.route("/lgpd/consentir", methods=["POST"])
def lgpd_consentir():
    """Registra o consentimento LGPD do cliente."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    consentido = bool(data.get("consentido", False))
    if not consentido:
        return jsonify({"ok": False, "erro": "O consentimento é obrigatório."}), 400

    agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db = master_db()
    try:
        db.execute(
            "UPDATE clientes_pwa SET lgpd_consent=1, lgpd_consent_at=? WHERE id=?",
            (agora, customer_id),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_LGPD_CONSENTIMENTO", "Consentimento LGPD registrado.")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao registrar consentimento LGPD.")
        return jsonify({"ok": False, "erro": "Não foi possível registrar o consentimento."}), 500

    return jsonify({"ok": True, "mensagem": "Consentimento registrado."})


@cliente_api_bp.route("/lgpd/status", methods=["GET"])
def lgpd_status():
    """Retorna o status do consentimento LGPD do cliente."""
    customer_id = _require_client_login()
    db = master_db()
    cliente = db.execute(
        "SELECT lgpd_consent, lgpd_consent_at FROM clientes_pwa WHERE id=?", (customer_id,)
    ).fetchone()
    if not cliente:
        abort(404, "Cliente não encontrado.")
    return jsonify({
        "ok": True,
        "consentido": bool(cliente["lgpd_consent"]),
        "consentido_em": cliente["lgpd_consent_at"],
    })


@cliente_api_bp.route("/conta/excluir", methods=["POST"])
def excluir_conta():
    """Exclui a conta do cliente (anonimiza dados pessoais, mantém pedidos para auditoria fiscal)."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    senha = str(data.get("senha", "")).strip()
    if not senha:
        return jsonify({"ok": False, "erro": "Informe a senha para confirmar a exclusão."}), 400

    db = master_db()
    cliente = db.execute(
        "SELECT senha_hash, ativo FROM clientes_pwa WHERE id=?", (customer_id,)
    ).fetchone()
    if not cliente or not cliente["ativo"]:
        return jsonify({"ok": False, "erro": "Cliente não encontrado ou inativo."}), 404

    if not check_password_hash(cliente["senha_hash"], senha):
        return jsonify({"ok": False, "erro": "Senha incorreta."}), 401

    try:
        # Anonimiza dados pessoais mas mantém o registro para auditoria fiscal
        db.execute(
            "UPDATE clientes_pwa SET nome=?, email=?, cpf_cnpj=?, telefone=?, endereco_entrega=?, "
            "ativo=0, senha_hash=?, totp_secret=NULL, totp_enabled=0, totp_recovery_hashes=NULL, "
            "lgpd_consent=0, lgpd_consent_at=NULL WHERE id=?",
            (
                "CLIENTE_EXCLUIDO", "cliente_excluido@example.com", "", "", "",
                generate_password_hash(secrets.token_urlsafe(32)), customer_id,
            ),
        )
        db.commit()
        write_audit(customer_id, empresa_id, "PWA_CONTA_EXCLUIDA", "Conta do cliente excluída (anonimizada).")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao excluir conta do cliente.")
        return jsonify({"ok": False, "erro": "Não foi possível excluir a conta."}), 500

    # Encerra a sessão do cliente
    session.pop("customer_id", None)
    session.pop("customer_name", None)
    session.pop("customer_email", None)
    session.pop("customer_empresa_id", None)

    return jsonify({"ok": True, "mensagem": "Conta excluída com sucesso."})
