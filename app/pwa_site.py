"""Serve o PWA (clientes) a partir da pasta ``pwa/`` do projeto.

O PWA é um conjunto de arquivos estáticos (HTML/CSS/JS). Ele fica no mesmo
domínio da aplicação Flask, então as chamadas a ``/api/cliente`` compartilham o
cookie de sessão. A rota ``/pwa/js/config.js`` é gerada em tempo de execução
para expor somente o Client ID público do Google (nunca o segredo).
"""
import json
import os

from flask import (
    Blueprint, Response, abort, current_app, redirect, send_from_directory, url_for,
)

pwa_site_bp = Blueprint("pwa_site", __name__)


def _pwa_dir():
    # current_app.root_path aponta para a pasta ``app/``; o PWA fica na raiz.
    return os.path.join(os.path.dirname(current_app.root_path), "pwa")


def _safe_filename(filename):
    parts = filename.replace("\\", "/").split("/")
    if any(not part or part.startswith(".") for part in parts):
        abort(404)
    return filename


@pwa_site_bp.get("/pwa/js/config.js")
def config_js():
    client_id = current_app.config.get("GOOGLE_OAUTH_CLIENT_ID", "") or ""
    body = "window.PLIFT_CONFIG = " + json.dumps(
        {"googleClientId": client_id}, ensure_ascii=False
    ) + ";"
    return Response(body, mimetype="application/javascript")


@pwa_site_bp.get("/pwa/loja/<db_key>")
def loja(db_key):
    """Atalho de divulgacao por loja.

    Cada empresa recebe um link proprio (``/pwa/loja/<db_key>``) para divulgar
    o app. A pagina de login le o parametro ``loja`` e ja entra naquela loja,
    sem o cliente precisar escolher. Lojas inativas ou sem PWA habilitado
    caem no login com um aviso.
    """
    from .db import master_db

    row = master_db().execute(
        "SELECT db_key FROM companies "
        "WHERE db_key=? AND active=1 AND pwa_pedidos_ativo=1",
        (db_key,),
    ).fetchone()
    if not row:
        return redirect(url_for("pwa_site.index", loja_indisponivel="1"))
    return redirect(url_for("pwa_site.index", loja=row["db_key"]))


@pwa_site_bp.get("/pwa/")
@pwa_site_bp.get("/pwa")
def index():
    return send_from_directory(_pwa_dir(), "index.html")


@pwa_site_bp.get("/pwa/<path:filename>")
def asset(filename):
    return send_from_directory(_pwa_dir(), _safe_filename(filename))
