"""API para clientes do PWA de pedidos.

Endpoints usados pelo aplicativo web progressivo do cliente:
- cadastro, login, listagem de lojas habilitadas, catalogo de produtos
- criacao e consulta de pedidos
"""
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
from flask import Blueprint, abort, jsonify, request, session, current_app
from werkzeug.security import check_password_hash, generate_password_hash

from .db import master_db, tenant_path, write_audit, _connect
from .services.accounts import valid_password, valid_email
from .services.clients import normalize_document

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


def _require_client_login():
    """Retorna o id do cliente autenticado ou aborta 401."""
    customer_id = session.get("customer_id")
    if not customer_id:
        abort(401, "Necessario fazer login.")
    return customer_id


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
            "endereco_entrega,empresa_id) VALUES(?,?,?,?,?,?,?)",
            (nome, email, senha_hash, cpf_cnpj, telefone, endereco, empresa_id),
        )
        db.commit()
        write_audit(None, empresa_id, "PWA_CADASTRO_CLIENTE",
                    f"email={email}; empresa={empresa_id}")
    except sqlite3.IntegrityError:
        db.rollback()
        return jsonify({"ok": False, "erro": "E-mail ou CPF/CNPJ ja cadastrado."}), 409
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao cadastrar cliente PWA.")
        return jsonify({"ok": False, "erro": "Nao foi possivel cadastrar."}), 500
    return jsonify({"ok": True, "mensagem": "Cadastro realizado com sucesso."}), 201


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
        "SELECT id, nome, email, senha_hash, ativo, empresa_id FROM clientes_pwa "
        "WHERE email=?",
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
    return jsonify({"ok": True, "cliente": {
        "id": row["id"], "nome": row["nome"], "email": row["email"],
    }})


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
        itens = db.execute(
            "SELECT id, sku, name, category, price_cents, stock FROM products "
            "WHERE active=1 ORDER BY category, name",
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "produtos": [
        {"id": p["id"], "sku": p["sku"], "nome": p["name"], "categoria": p["category"],
         "preco_cents": p["price_cents"], "estoque": p["stock"]} for p in itens
    ]})


@cliente_api_bp.route("/pedidos", methods=["POST"])
def criar_pedido():
    """Cria um novo pedido do cliente via PWA."""
    customer_id = _require_client_login()
    empresa_id = session.get("customer_empresa_id")
    if not empresa_id:
        abort(400, "Cliente sem empresa vinculada.")

    data = request.get_json(silent=True) or {}
    itens = data.get("itens", [])
    forma_pagamento = str(data.get("forma_pagamento_prevista", "")).strip()
    endereco = str(data.get("endereco_entrega", "")).strip()
    observacoes = str(data.get("observacoes", "")).strip()

    if not itens or not isinstance(itens, list):
        return jsonify({"ok": False, "erro": "Informe ao menos um item."}), 400
    if forma_pagamento not in ("DINHEIRO", "PIX", "CARTAO", "DEBITO", "CREDITO"):
        return jsonify({"ok": False, "erro": "Forma de pagamento invalida."}), 400

    db = _get_tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        total_cents = 0
        linhas = []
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
            line_total = produto["price_cents"] * qty
            total_cents += line_total
            linhas.append((produto_id, produto["name"], qty,
                           produto["price_cents"], line_total))

        codigo = "PWA" + secrets.token_hex(6).upper()
        cur = db.execute(
            "INSERT INTO pedidos_pwa(codigo, cliente_id, status, total_cents,"
            " forma_pagamento_prevista, endereco_entrega, observacoes)"
            " VALUES(?,?,'PENDENTE',?,?,?,?)",
            (codigo, customer_id, total_cents, forma_pagamento, endereco, observacoes),
        )
        pedido_id = cur.lastrowid
        db.executemany(
            "INSERT INTO itens_pedido_pwa(pedido_id, produto_id, produto_nome, qty,"
            " preco_unitario_cents, linha_total_cents) VALUES(?,?,?,?,?,?)",
            [(pedido_id, p[0], p[1], p[2], p[3], p[4]) for p in linhas],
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
        "total_cents": total_cents,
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
            "SELECT id, codigo, status, total_cents, forma_pagamento_prevista,"
            " criado_em FROM pedidos_pwa WHERE cliente_id=? ORDER BY criado_em DESC",
            (customer_id,),
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "pedidos": [
        {"id": r["id"], "codigo": r["codigo"], "status": r["status"],
         "total_cents": r["total_cents"],
         "forma_pagamento_prevista": r["forma_pagamento_prevista"],
         "criado_em": r["criado_em"]} for r in rows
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
            "SELECT produto_nome, qty, preco_unitario_cents, linha_total_cents "
            "FROM itens_pedido_pwa WHERE pedido_id=? ORDER BY id",
            (pedido_id,),
        ).fetchall()
    finally:
        db.close()
    return jsonify({"ok": True, "pedido": {
        "id": pedido["id"], "codigo": pedido["codigo"], "status": pedido["status"],
        "total_cents": pedido["total_cents"],
        "forma_pagamento_prevista": pedido["forma_pagamento_prevista"],
        "endereco_entrega": pedido["endereco_entrega"],
        "observacoes": pedido["observacoes"],
        "criado_em": pedido["criado_em"],
        "itens": [
            {"produto": i["produto_nome"], "qty": i["qty"],
             "preco_unitario_cents": i["preco_unitario_cents"],
             "linha_total_cents": i["linha_total_cents"]} for i in itens
        ],
    }})
