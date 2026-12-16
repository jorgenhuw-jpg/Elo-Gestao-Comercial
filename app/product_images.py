"""Serve as fotos dos produtos cadastradas no Gestão PDV.

As imagens ficam em uma pasta isolada por loja (db_key). A rota só entrega o
arquivo quando a sessão pertence à mesma empresa, evitando que uma loja acesse
as fotos de outra apenas trocando a URL.
"""
import os
import re

from flask import Blueprint, abort, current_app, send_from_directory, session

from .db import master_db

product_images_bp = Blueprint("product_images", __name__)

_DB_KEY_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_FILENAME_RE = re.compile(r"[A-Za-z0-9_-]{16,120}\.(?:jpe?g|png|webp)", re.IGNORECASE)


def _sessao_db_key():
    """db_key da empresa da sessão (gestão ou cliente do PWA)."""
    company_id = None
    if session.get("user"):
        company_id = (session.get("company") or {}).get("id")
    if not company_id:
        company_id = session.get("customer_empresa_id")
    if not company_id:
        return None
    row = master_db().execute(
        "SELECT db_key FROM companies WHERE id=? AND active=1", (company_id,)
    ).fetchone()
    return row["db_key"] if row else None


@product_images_bp.get("/produtos-imagens/<db_key>/<filename>")
def imagem_produto(db_key, filename):
    if not _DB_KEY_RE.fullmatch(db_key) or not _FILENAME_RE.fullmatch(filename):
        abort(404)
    if _sessao_db_key() != db_key:
        abort(404)
    pasta = os.path.join(current_app.config["PRODUCT_IMAGE_DIR"], db_key)
    if not os.path.isdir(pasta):
        abort(404)
    return send_from_directory(pasta, filename)
