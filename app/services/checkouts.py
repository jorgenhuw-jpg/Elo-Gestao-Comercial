"""Expiração de checkouts online e liberação das reservas de estoque.

Um checkout pendente reserva unidades e impede o fechamento do caixa. Sem um
prazo, um abandono do cliente bloquearia a operação para sempre. O prazo é
contado em UTC, no mesmo formato de ``CURRENT_TIMESTAMP`` usado pelo SQLite.
"""
from datetime import datetime, timedelta, timezone

CHECKOUT_TTL_MINUTES = 30
CHECKOUT_TTL_SQL = f"+{CHECKOUT_TTL_MINUTES} minutes"


def expiration_timestamp(now=None):
    """Instante de expiração (agora + TTL) no formato TEXT do SQLite."""
    moment = now or datetime.now(timezone.utc)
    return (moment.astimezone(timezone.utc) + timedelta(minutes=CHECKOUT_TTL_MINUTES)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def is_expired(value, now=None):
    """Compara o prazo armazenado com o relógio atual, sem depender do fuso local."""
    if not value:
        return False
    try:
        expires = datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        try:
            expires = datetime.fromisoformat(str(value)).astimezone(timezone.utc).replace(tzinfo=None)
        except (TypeError, ValueError):
            return False
    moment = now or datetime.now(timezone.utc)
    return expires <= moment.astimezone(timezone.utc).replace(tzinfo=None)


def expire_stale_checkouts(db, commit=True):
    """Marca checkouts vencidos como EXPIRED e devolve quantos foram alterados.

    Checkouts antigos, criados antes de ``expires_at`` existir, recebem um prazo
    retroativo a partir de ``created_at``. Assim nenhum pagamento abandonado
    antigo continua reservando estoque ou travando o caixa.
    """
    db.execute(
        "UPDATE payment_checkouts SET expires_at=datetime(created_at, ?) "
        "WHERE status='PENDING' AND expires_at IS NULL",
        (CHECKOUT_TTL_SQL,),
    )
    cursor = db.execute(
        "UPDATE payment_checkouts SET status='EXPIRED',updated_at=CURRENT_TIMESTAMP "
        "WHERE status='PENDING' AND expires_at IS NOT NULL "
        "AND datetime(expires_at) <= datetime('now')"
    )
    if commit:
        db.commit()
    return cursor.rowcount
