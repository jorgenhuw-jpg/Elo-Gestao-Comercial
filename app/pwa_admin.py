"""Gestão de pedidos online (PWA) pelo lado da empresa.

Permite ao ADMIN, ADMIN_LOJA e LOJA:
- listar pedidos pendentes e aceitos
- aceitar, recusar, marcar em preparo, finalizar, entregar ou cancelar um pedido
- converter um pedido online em venda no PDV
"""
import json
import sqlite3
from datetime import datetime
from flask import Blueprint, abort, current_app, flash, redirect, render_template, \
    request, session, url_for
from .db import master_db, tenant_path, _connect, write_audit
from .sales import PAY_METHODS
from .security import roles_required
from .services.documents import company_profile, seller_name
from .services.pwa_sales import backfill_pedidos_entregues, create_sale_from_pwa_pedido

pwa_admin_bp = Blueprint("pwa_admin", __name__, url_prefix="/pwa")


def _company_of_actor():
    """Retorna o id da empresa do usuário logado."""
    user = session["user"]
    if user["role"] == "ADMIN":
        return (session.get("company") or {}).get("id")
    return user.get("company_id")


def _tenant_conn(empresa_id):
    """Retorna conexão com o banco da empresa (tenant)."""
    row = master_db().execute(
        "SELECT db_key FROM companies WHERE id=? AND active=1", (empresa_id,)
    ).fetchone()
    if not row:
        abort(404, "Empresa não encontrada.")
    return _connect(tenant_path(row["db_key"]))


@pwa_admin_bp.get("/pedidos")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def pedidos_online():
    """Lista pedidos online (PWA) da empresa."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        flash("Selecione uma empresa antes de gerenciar pedidos online.", "warning")
        return redirect(url_for("admin.companies"))
    status = request.args.get("status", "").upper()
    db = _tenant_conn(empresa_id)
    try:
        query = ("SELECT p.* FROM pedidos_pwa p")
        args = []
        conditions = []
        if status in (
            "PENDENTE", "ACEITO", "EM_PREPARACAO", "PRONTO", "ENTREGUE",
            "AGUARDANDO_PAGAMENTO", "PAGAMENTO_CONFIRMADO", "CANCELADO",
        ):
            conditions.append("p.status=?")
            args.append(status)
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY p.criado_em DESC LIMIT 200"
        rows = db.execute(query, args).fetchall()
        # Itens e complementos de cada pedido (complementos não alteram o preço).
        itens_por_pedido = {}
        ids = [r["id"] for r in rows]
        if ids:
            marcadores = ",".join("?" for _ in ids)
            itens = db.execute(
                "SELECT pedido_id, produto_nome, qty, opcoes_json FROM itens_pedido_pwa "
                f"WHERE pedido_id IN ({marcadores}) ORDER BY id",
                ids,
            ).fetchall()
            for item in itens:
                try:
                    opcoes = json.loads(item["opcoes_json"] or "[]")
                except (TypeError, ValueError):
                    opcoes = []
                if not isinstance(opcoes, list):
                    opcoes = []
                itens_por_pedido.setdefault(item["pedido_id"], []).append({
                    "nome": item["produto_nome"],
                    "qty": item["qty"],
                    "opcoes": [
                        o.get("nome") for o in opcoes
                        if isinstance(o, dict) and o.get("nome")
                    ],
                })
            vendas = db.execute(
                "SELECT origin_pwa_pedido_id, id, receipt_code FROM sales "
                f"WHERE origin_pwa_pedido_id IN ({marcadores})",
                ids,
            ).fetchall()
            vendas_por_pedido = {
                v["origin_pwa_pedido_id"]: {
                    "id": v["id"], "codigo": v["receipt_code"]
                }
                for v in vendas
            }
            avaliacoes = db.execute(
                f"SELECT pedido_id, estrelas, comentario FROM avaliacoes_pedido "
                f"WHERE pedido_id IN ({marcadores})",
                ids,
            ).fetchall()
            avaliacoes_por_pedido = {
                a["pedido_id"]: {
                    "estrelas": a["estrelas"],
                    "comentario": a["comentario"] or "",
                }
                for a in avaliacoes
            }
        else:
            vendas_por_pedido = {}
            avaliacoes_por_pedido = {}
        # Enriquece com dados do cliente (tabela clientes_pwa está no master)
        resultado = []
        for row in rows:
            d = dict(row)
            cliente = master_db().execute(
                "SELECT nome, email, telefone FROM clientes_pwa WHERE id=?", (d["cliente_id"],)
            ).fetchone()
            d["cliente_nome"] = d.get("cliente_nome") or (cliente["nome"] if cliente else "—")
            d["cliente_email"] = cliente["email"] if cliente else ""
            d["cliente_telefone"] = d.get("cliente_telefone") or (cliente["telefone"] if cliente else "")
            d["consumo_label"] = "Na loja" if d.get("tipo_consumo") == "LOJA" else "Entrega"
            d["venda"] = vendas_por_pedido.get(d["id"])
            d["avaliacao"] = avaliacoes_por_pedido.get(d["id"])
            resultado.append(d)
        rows = resultado
    finally:
        db.close()
    return render_template("pwa_pedidos.html", pedidos=rows, status=status,
                           empresa_id=empresa_id, itens_por_pedido=itens_por_pedido)


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/aceitar")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def aceitar_pedido(pedido_id):
    """Aceita um pedido online pendente e abre a impressão para a cozinha."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status, cliente_id FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] != "PENDENTE":
            db.rollback()
            flash("Este pedido não está mais pendente.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        db.execute(
            "UPDATE pedidos_pwa SET status='ACEITO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_ACEITO",
                    f"pedido={pedido_id}; cliente={pedido['cliente_id']}")
        flash("Pedido aceito. Impressão aberta para a cozinha.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao aceitar pedido PWA.")
        flash("Não foi possível aceitar o pedido. Tente novamente.", "danger")
        return redirect(url_for("pwa_admin.pedidos_online"))
    finally:
        db.close()
    return redirect(url_for("pwa_admin.imprimir_pedido", pedido_id=pedido_id, print=1))


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/preparo")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def preparo_pedido(pedido_id):
    """Marca um pedido aceito como em preparo."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status, cliente_id FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] != "ACEITO":
            db.rollback()
            flash("O pedido precisa estar aceito para entrar em preparo.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        db.execute(
            "UPDATE pedidos_pwa SET status='EM_PREPARACAO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_EM_PREPARO",
                    f"pedido={pedido_id}; cliente={pedido['cliente_id']}")
        flash("Pedido em preparo.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao marcar pedido PWA em preparo.")
        flash("Não foi possível atualizar o pedido. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/recusar")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def recusar_pedido(pedido_id):
    """Recusa um pedido online pendente."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    motivo = request.form.get("motivo", "").strip()
    if not motivo:
        flash("Informe o motivo da recusa.", "danger")
        return redirect(url_for("pwa_admin.pedidos_online"))
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status, cliente_id FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] != "PENDENTE":
            db.rollback()
            flash("Este pedido não está mais pendente.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        db.execute(
            "UPDATE pedidos_pwa SET status='CANCELADO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_RECUSADO",
                    f"pedido={pedido_id}; motivo={motivo[:200]}")
        flash("Pedido recusado.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao recusar pedido PWA.")
        flash("Não foi possível recusar o pedido. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/pronto")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def pronto_pedido(pedido_id):
    """Marca o pedido como pronto para retirada/entrega."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] not in ("ACEITO", "EM_PREPARACAO"):
            db.rollback()
            flash("O pedido precisa estar aceito ou em preparação.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        db.execute(
            "UPDATE pedidos_pwa SET status='PRONTO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_PRONTO",
                    f"pedido={pedido_id}")
        flash("Pedido marcado como pronto.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao marcar pedido como pronto.")
        flash("Não foi possível atualizar o pedido. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/entregar")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def entregar_pedido(pedido_id):
    """Entrega o pedido e o coloca automaticamente em aguardo de pagamento."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] != "PRONTO":
            db.rollback()
            flash("O pedido precisa estar pronto para ser entregue.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.execute(
            "UPDATE pedidos_pwa SET status='AGUARDANDO_PAGAMENTO', atualizado_em=? WHERE id=?",
            (agora, pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_ENTREGUE",
                    f"pedido={pedido_id}; status=AGUARDANDO_PAGAMENTO")
        flash("Pedido entregue. Aguardando confirmação do pagamento.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao entregar pedido PWA.")
        flash("Não foi possível atualizar o pedido. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/confirmar-pagamento")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def confirmar_pagamento_pedido(pedido_id):
    """Confirma o pagamento no PDV e registra a venda unificada em sales."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status, codigo, total_cents, forma_pagamento_prevista "
            "FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] != "AGUARDANDO_PAGAMENTO":
            db.rollback()
            flash("O pedido precisa estar aguardando pagamento.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        caixa = db.execute(
            "SELECT id FROM cash_sessions WHERE status='OPEN' LIMIT 1"
        ).fetchone()
        if not caixa:
            db.rollback()
            flash("Abra o caixa antes de confirmar o pagamento.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        metodo = (request.form.get("method", "").strip().upper()
                  or (pedido["forma_pagamento_prevista"] or "").upper())
        if metodo not in PAY_METHODS:
            db.rollback()
            flash("Informe uma forma de pagamento válida (DINHEIRO, PIX, DEBITO ou CREDITO).", "danger")
            return redirect(url_for("pwa_admin.pedidos_online"))
        venda_id, codigo_venda, criada = create_sale_from_pwa_pedido(
            db, pedido_id, caixa["id"], session["user"]["id"], metodo
        )
        db.execute(
            "UPDATE pedidos_pwa SET status='PAGAMENTO_CONFIRMADO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(
            session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_PAGAMENTO_CONFIRMADO",
            f"pedido={pedido_id}; venda={venda_id}; comprovante={codigo_venda}; "
            f"metodo={metodo}; nova_venda={1 if criada else 0}",
        )
        flash(f"Pagamento confirmado. Venda {codigo_venda} registrada no caixa.", "success")
    except ValueError as exc:
        db.rollback()
        current_app.logger.warning("Pagamento PWA recusado: %s", exc)
        flash(str(exc), "danger")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao confirmar pagamento PWA.")
        flash("Não foi possível confirmar o pagamento. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.post("/pedidos/backfill-vendas")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def backfill_vendas_pwa():
    """Gera vendas para pedidos PWA antigos entregues e sem venda vinculada."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        criadas = backfill_pedidos_entregues(db, session["user"]["id"])
        db.commit()
        write_audit(
            session["user"]["id"], empresa_id, "PDV_PWA_BACKFILL_VENDAS",
            f"vendas_criadas={len(criadas)}",
        )
        flash(f"{len(criadas)} venda(s) gerada(s) a partir de pedidos PWA entregues.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha no backfill de vendas PWA.")
        flash("Não foi possível executar o backfill. Veja os logs.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))


@pwa_admin_bp.get("/pedidos/<int:pedido_id>/imprimir")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def imprimir_pedido(pedido_id):
    """Exibe uma comanda de preparo do pedido online para impressão."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    db = _tenant_conn(empresa_id)
    try:
        pedido = db.execute(
            "SELECT * FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            abort(404)
        itens = db.execute(
            "SELECT produto_nome, qty, opcoes_json FROM itens_pedido_pwa "
            "WHERE pedido_id=? ORDER BY id",
            (pedido_id,),
        ).fetchall()
    finally:
        db.close()

    cliente = master_db().execute(
        "SELECT nome, email, telefone, endereco_entrega FROM clientes_pwa WHERE id=?",
        (pedido["cliente_id"],),
    ).fetchone()

    linhas = []
    for item in itens:
        try:
            opcoes = json.loads(item["opcoes_json"] or "[]")
        except (TypeError, ValueError):
            opcoes = []
        if not isinstance(opcoes, list):
            opcoes = []
        linhas.append({
            "nome": item["produto_nome"],
            "qty": item["qty"],
            "opcoes": [
                o.get("nome") for o in opcoes
                if isinstance(o, dict) and o.get("nome")
            ],
        })

    pedido_ctx = dict(pedido)
    pedido_ctx["cliente_nome"] = pedido_ctx.get("cliente_nome") or (cliente["nome"] if cliente else "—")
    pedido_ctx["cliente_email"] = cliente["email"] if cliente else ""
    pedido_ctx["cliente_telefone"] = pedido_ctx.get("cliente_telefone") or (cliente["telefone"] if cliente else "")
    pedido_ctx["endereco_entrega"] = pedido_ctx.get("endereco_entrega") or (cliente["endereco_entrega"] if cliente else "")
    pedido_ctx["consumo_label"] = "Consumo na loja" if pedido_ctx.get("tipo_consumo") == "LOJA" else "Entrega"

    return render_template(
        "pwa_pedido_print.html",
        pedido=pedido_ctx,
        itens=linhas,
        store=company_profile(empresa_id),
        atendente=seller_name(session["user"].get("id")),
    )


@pwa_admin_bp.post("/pedidos/<int:pedido_id>/cancelar")
@roles_required("ADMIN", "ADMIN_LOJA", "LOJA")
def cancelar_pedido(pedido_id):
    """Cancela um pedido online."""
    empresa_id = _company_of_actor()
    if not empresa_id:
        abort(403)
    motivo = request.form.get("motivo", "").strip()
    if not motivo:
        flash("Informe o motivo do cancelamento.", "danger")
        return redirect(url_for("pwa_admin.pedidos_online"))
    db = _tenant_conn(empresa_id)
    try:
        db.execute("BEGIN IMMEDIATE")
        pedido = db.execute(
            "SELECT id, status FROM pedidos_pwa WHERE id=?", (pedido_id,)
        ).fetchone()
        if not pedido:
            db.rollback()
            abort(404)
        if pedido["status"] in (
            "ENTREGUE", "PAGAMENTO_CONFIRMADO", "CANCELADO", "CANCELLED",
        ):
            db.rollback()
            flash("Este pedido não pode ser cancelado.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        if pedido["status"] == "PENDENTE":
            db.rollback()
            flash("Pedidos ainda não aceitos devem ser recusados. O cliente pode cancelar pelo app.", "warning")
            return redirect(url_for("pwa_admin.pedidos_online"))
        db.execute(
            "UPDATE pedidos_pwa SET status='CANCELADO', atualizado_em=? WHERE id=?",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pedido_id))
        db.commit()
        write_audit(session["user"]["id"], empresa_id, "PDV_PEDIDO_ONLINE_CANCELADO",
                    f"pedido={pedido_id}; motivo={motivo[:200]}")
        flash("Pedido cancelado.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Falha ao cancelar pedido PWA.")
        flash("Não foi possível cancelar o pedido. Tente novamente.", "danger")
    finally:
        db.close()
    return redirect(url_for("pwa_admin.pedidos_online"))
