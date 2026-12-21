"""Acesso SQLite. Cada empresa recebe um arquivo e tabelas próprios."""
import os
import re
import sqlite3
from datetime import datetime
from flask import current_app, g, session

DEFAULT_ANNUAL_LIMIT_CENTS = 8_100_000

MASTER_SCHEMA = f"""
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS companies (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, document TEXT, db_key TEXT NOT NULL UNIQUE,
 phone TEXT NOT NULL DEFAULT '', zip TEXT NOT NULL DEFAULT '',
 street TEXT NOT NULL DEFAULT '', number TEXT NOT NULL DEFAULT '',
 complement TEXT NOT NULL DEFAULT '', district TEXT NOT NULL DEFAULT '',
 city TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT '',
 annual_limit_cents INTEGER NOT NULL DEFAULT {DEFAULT_ANNUAL_LIMIT_CENTS}, active INTEGER NOT NULL DEFAULT 1,\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
 password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('ADMIN','ADMIN_LOJA','LOJA','VENDEDOR')),
 company_id INTEGER REFERENCES companies(id), active INTEGER NOT NULL DEFAULT 1,\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
 totp_secret TEXT, totp_enabled INTEGER NOT NULL DEFAULT 0,
 totp_recovery_hashes TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_log (
 id INTEGER PRIMARY KEY, user_id INTEGER, company_id INTEGER, action TEXT NOT NULL,
 detail TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS login_attempts (
 identity_key TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
 window_started REAL NOT NULL, blocked_until REAL
);
CREATE TABLE IF NOT EXISTS auth_sessions (
 token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
 expires_at REAL NOT NULL, last_seen REAL
);
CREATE TABLE IF NOT EXISTS web_sessions (
 sid_hash TEXT PRIMARY KEY, payload TEXT NOT NULL,
 expires_at REAL NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_web_sessions_expires ON web_sessions(expires_at);
CREATE TABLE IF NOT EXISTS client_login_attempts (
 identity_key TEXT PRIMARY KEY, attempts INTEGER NOT NULL,
 window_started REAL NOT NULL, blocked_until REAL
);
CREATE TABLE IF NOT EXISTS clientes_pwa (
 id INTEGER PRIMARY KEY, nome TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
 senha_hash TEXT NOT NULL, cpf_cnpj TEXT NOT NULL DEFAULT '',
 telefone TEXT NOT NULL DEFAULT '', endereco_entrega TEXT NOT NULL DEFAULT '',
 empresa_id INTEGER REFERENCES companies(id), ativo INTEGER NOT NULL DEFAULT 1,
 criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 google_sub TEXT,
 totp_secret TEXT, totp_enabled INTEGER NOT NULL DEFAULT 0,
 totp_recovery_hashes TEXT,
 lgpd_consent INTEGER NOT NULL DEFAULT 0, lgpd_consent_at TEXT
);
"""

TENANT_SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS products (
 id INTEGER PRIMARY KEY, sku TEXT UNIQUE, name TEXT NOT NULL, category TEXT NOT NULL DEFAULT '',
 cost_cents INTEGER NOT NULL DEFAULT 0, price_cents INTEGER NOT NULL,
 stock INTEGER NOT NULL DEFAULT 0, min_stock INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, image_path TEXT NOT NULL DEFAULT '',\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS product_option_groups (
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, name TEXT NOT NULL,
 required INTEGER NOT NULL DEFAULT 0, min_options INTEGER NOT NULL DEFAULT 0,
 max_options INTEGER NOT NULL DEFAULT 1, active INTEGER NOT NULL DEFAULT 1,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS product_options (
 id INTEGER PRIMARY KEY, group_id INTEGER NOT NULL, name TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS clients (
 id INTEGER PRIMARY KEY, person_type TEXT NOT NULL DEFAULT 'PF',
 name TEXT NOT NULL, trade_name TEXT NOT NULL DEFAULT '',
 document TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
 email TEXT NOT NULL DEFAULT '', zip TEXT NOT NULL DEFAULT '',
 street TEXT NOT NULL DEFAULT '', number TEXT NOT NULL DEFAULT '',
 complement TEXT NOT NULL DEFAULT '', district TEXT NOT NULL DEFAULT '',
 city TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT '',
 delivery_same INTEGER NOT NULL DEFAULT 1,
 delivery_zip TEXT NOT NULL DEFAULT '', delivery_street TEXT NOT NULL DEFAULT '',
 delivery_number TEXT NOT NULL DEFAULT '', delivery_complement TEXT NOT NULL DEFAULT '',
 delivery_district TEXT NOT NULL DEFAULT '', delivery_city TEXT NOT NULL DEFAULT '',
 delivery_state TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
 marketing_consent INTEGER NOT NULL DEFAULT 0,
 active INTEGER NOT NULL DEFAULT 1,\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS suppliers (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, document TEXT NOT NULL DEFAULT '',
 phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS cash_sessions (
 id INTEGER PRIMARY KEY, opened_by INTEGER NOT NULL, opening_cents INTEGER NOT NULL,
 opened_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, closed_by INTEGER, closing_cents INTEGER,
 closed_at TEXT, status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','CLOSED'))
);
CREATE TABLE IF NOT EXISTS cash_moves (
 id INTEGER PRIMARY KEY, cash_id INTEGER NOT NULL REFERENCES cash_sessions(id), user_id INTEGER NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('SUPRIMENTO','SANGRIA')), amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
 note TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sales (
 id INTEGER PRIMARY KEY, receipt_code TEXT NOT NULL UNIQUE, cash_id INTEGER NOT NULL REFERENCES cash_sessions(id),
 client_id INTEGER REFERENCES clients(id), user_id INTEGER NOT NULL, subtotal_cents INTEGER NOT NULL,
 discount_cents INTEGER NOT NULL DEFAULT 0, total_cents INTEGER NOT NULL,
 cash_received_cents INTEGER NOT NULL DEFAULT 0, change_cents INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'COMPLETED',
 source TEXT NOT NULL DEFAULT 'PDV' CHECK(source IN ('PDV','PWA')),
 origin_pwa_pedido_id INTEGER UNIQUE,
 pwa_pedido_codigo TEXT NOT NULL DEFAULT '',
 pwa_cliente_nome TEXT NOT NULL DEFAULT '',
 pwa_cliente_telefone TEXT NOT NULL DEFAULT '',
 pwa_tipo_consumo TEXT NOT NULL DEFAULT '',
 pwa_forma_pagamento TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, cancelled_at TEXT, cancelled_by INTEGER, cancel_note TEXT
);
CREATE TABLE IF NOT EXISTS sale_items (
 id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id), product_id INTEGER NOT NULL,
 product_name TEXT NOT NULL, qty INTEGER NOT NULL, unit_price_cents INTEGER NOT NULL,
 unit_cost_cents INTEGER NOT NULL, line_total_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
 id INTEGER PRIMARY KEY, order_code TEXT NOT NULL UNIQUE,
 client_id INTEGER REFERENCES clients(id), user_id INTEGER NOT NULL,
 subtotal_cents INTEGER NOT NULL, discount_cents INTEGER NOT NULL DEFAULT 0,
 total_cents INTEGER NOT NULL, notes TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','CONVERTED','CANCELLED')),
 sale_id INTEGER REFERENCES sales(id),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 converted_at TEXT, cancelled_at TEXT, cancelled_by INTEGER, cancel_note TEXT
);
CREATE TABLE IF NOT EXISTS order_items (
 id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL REFERENCES orders(id),
 product_id INTEGER NOT NULL, product_name TEXT NOT NULL, qty INTEGER NOT NULL,
 unit_price_cents INTEGER NOT NULL, unit_cost_cents INTEGER NOT NULL,
 line_total_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payments (
 id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL REFERENCES sales(id), method TEXT NOT NULL,
 amount_cents INTEGER NOT NULL CHECK(amount_cents>0), provider TEXT,
 external_payment_id TEXT, status TEXT NOT NULL DEFAULT 'APPROVED'
);
CREATE TABLE IF NOT EXISTS payment_provider_configs (
 provider TEXT PRIMARY KEY CHECK(provider IN ('MERCADO_PAGO','PAGBANK','ASAAS','STRIPE','PAGARME')),
 credentials_ciphertext TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1)),
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS payment_checkouts (
 id INTEGER PRIMARY KEY, provider TEXT NOT NULL CHECK(provider IN ('MERCADO_PAGO','PAGBANK','ASAAS','STRIPE','PAGARME')),
 external_reference TEXT NOT NULL UNIQUE, external_payment_id TEXT,
 status TEXT NOT NULL CHECK(status IN ('PENDING','APPROVED','REJECTED','CANCELLED','EXPIRED','ERROR')),
 method TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
 cash_id INTEGER NOT NULL REFERENCES cash_sessions(id), client_id INTEGER REFERENCES clients(id),
 user_id INTEGER NOT NULL, subtotal_cents INTEGER NOT NULL, discount_cents INTEGER NOT NULL DEFAULT 0,
 checkout_url TEXT NOT NULL DEFAULT '', pix_copy_paste TEXT NOT NULL DEFAULT '',
 expires_at TEXT, sale_id INTEGER REFERENCES sales(id), order_id INTEGER REFERENCES orders(id),
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS payment_checkout_items (
 id INTEGER PRIMARY KEY, checkout_id INTEGER NOT NULL REFERENCES payment_checkouts(id) ON DELETE CASCADE,
 product_id INTEGER NOT NULL, product_name TEXT NOT NULL, qty INTEGER NOT NULL,
 unit_price_cents INTEGER NOT NULL, unit_cost_cents INTEGER NOT NULL, line_total_cents INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS payment_webhook_events (
 id INTEGER PRIMARY KEY, provider TEXT NOT NULL, event_id TEXT NOT NULL,
 checkout_id INTEGER REFERENCES payment_checkouts(id), received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(provider,event_id)
);
CREATE TRIGGER IF NOT EXISTS products_stock_not_below_payment_reservations
BEFORE UPDATE OF stock ON products
WHEN NEW.stock < COALESCE((
 SELECT SUM(i.qty) FROM payment_checkout_items i
 JOIN payment_checkouts c ON c.id=i.checkout_id WHERE i.product_id=OLD.id AND c.status='PENDING'
 AND COALESCE(c.expires_at, datetime(c.created_at, '+30 minutes')) > datetime('now')
),0)
BEGIN SELECT RAISE(ABORT, 'Estoque reservado para pagamento pendente.'); END;
CREATE TRIGGER IF NOT EXISTS cash_cannot_close_with_pending_payment
BEFORE UPDATE OF status ON cash_sessions
WHEN NEW.status='CLOSED' AND EXISTS (
 SELECT 1 FROM payment_checkouts WHERE cash_id=OLD.id AND status='PENDING'
 AND COALESCE(expires_at, datetime(created_at, '+30 minutes')) > datetime('now')
)
BEGIN SELECT RAISE(ABORT, 'Há pagamentos pendentes neste caixa.'); END;
CREATE TABLE IF NOT EXISTS financial_entries (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('ENTRADA','SAIDA')),
 category TEXT NOT NULL, description TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
 due_date TEXT, paid_at TEXT, user_id INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS stock_moves (
 id INTEGER PRIMARY KEY, product_id INTEGER NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
 qty INTEGER NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS support_contacts (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, specialty TEXT NOT NULL DEFAULT '',
 phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '', remotely_url TEXT NOT NULL DEFAULT '',
 active INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_open_cash ON cash_sessions(status) WHERE status='OPEN';
CREATE INDEX IF NOT EXISTS ix_sales_created ON sales(created_at);
CREATE INDEX IF NOT EXISTS ix_orders_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS ix_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS ix_entries_paid ON financial_entries(paid_at);
CREATE TABLE IF NOT EXISTS system_events (
 id INTEGER PRIMARY KEY, event TEXT NOT NULL, detail TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS pedidos_pwa (
 id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE, cliente_id INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'PENDENTE' CHECK(status IN ('PENDENTE','ACEITO','EM_PREPARACAO','PRONTO','ENTREGUE','AGUARDANDO_PAGAMENTO','PAGAMENTO_CONFIRMADO','CANCELADO')),
 total_cents INTEGER NOT NULL CHECK(total_cents>0),
 forma_pagamento_prevista TEXT NOT NULL DEFAULT '', endereco_entrega TEXT NOT NULL DEFAULT '',
 observacoes TEXT NOT NULL DEFAULT '', criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 payment_provider TEXT, payment_external_id TEXT, payment_status TEXT DEFAULT 'PENDING',
 tipo_consumo TEXT NOT NULL DEFAULT 'ENTREGA', cliente_nome TEXT NOT NULL DEFAULT '',
 cliente_telefone TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS itens_pedido_pwa (
 id INTEGER PRIMARY KEY, pedido_id INTEGER NOT NULL REFERENCES pedidos_pwa(id) ON DELETE CASCADE,
 produto_id INTEGER NOT NULL, produto_nome TEXT NOT NULL, qty INTEGER NOT NULL,
 preco_unitario_cents INTEGER NOT NULL, linha_total_cents INTEGER NOT NULL,
 opcoes_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS cupons (
 id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE, tipo TEXT NOT NULL DEFAULT 'DESCONTO',
 valor_cents INTEGER NOT NULL DEFAULT 0 CHECK(valor_cents>=0),
 percentual INTEGER NOT NULL DEFAULT 0 CHECK(percentual>=0 AND percentual<=100),
 uso_maximo INTEGER NOT NULL DEFAULT 1 CHECK(uso_maximo>=1),
 uso_atual INTEGER NOT NULL DEFAULT 0 CHECK(uso_atual>=0),
 valido_de TEXT, valido_ate TEXT, ativo INTEGER NOT NULL DEFAULT 1,
 criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS avaliacoes_pedido (
 id INTEGER PRIMARY KEY, pedido_id INTEGER NOT NULL REFERENCES pedidos_pwa(id) ON DELETE CASCADE,
 cliente_id INTEGER NOT NULL, estrelas INTEGER NOT NULL CHECK(estrelas>=1 AND estrelas<=5),
 comentario TEXT NOT NULL DEFAULT '', criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 UNIQUE(pedido_id, cliente_id)
);
CREATE TRIGGER IF NOT EXISTS products_stock_integer_insert
BEFORE INSERT ON products
WHEN NEW.stock != CAST(NEW.stock AS INTEGER) OR NEW.min_stock != CAST(NEW.min_stock AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Estoque deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS products_stock_integer_update
BEFORE UPDATE OF stock, min_stock ON products
WHEN NEW.stock != CAST(NEW.stock AS INTEGER) OR NEW.min_stock != CAST(NEW.min_stock AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Estoque deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS sale_items_qty_integer_insert
BEFORE INSERT ON sale_items WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Quantidade vendida deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS sale_items_qty_integer_update
BEFORE UPDATE OF qty ON sale_items WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Quantidade vendida deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS order_items_qty_integer_insert
BEFORE INSERT ON order_items WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Quantidade do pedido deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS order_items_qty_integer_update
BEFORE UPDATE OF qty ON order_items WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Quantidade do pedido deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS stock_moves_qty_integer_insert
BEFORE INSERT ON stock_moves WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Movimentação deve usar unidades inteiras.'); END;
CREATE TRIGGER IF NOT EXISTS stock_moves_qty_integer_update
BEFORE UPDATE OF qty ON stock_moves WHEN NEW.qty != CAST(NEW.qty AS INTEGER)
BEGIN SELECT RAISE(ABORT, 'Movimentação deve usar unidades inteiras.'); END;
"""

def _connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn

def _ensure_columns(conn, table, columns):
    """Adiciona colunas novas em bancos já existentes (CREATE TABLE IF NOT EXISTS não altera)."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns:
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


# Campos do cadastro de clientes incluídos depois da primeira versão do sistema.
# O banco de cada empresa recebe uma cópia antes da primeira alteração.
CLIENT_COLUMNS = (
    ("person_type", "TEXT NOT NULL DEFAULT 'PF'"),
    ("trade_name", "TEXT NOT NULL DEFAULT ''"),
    ("zip", "TEXT NOT NULL DEFAULT ''"),
    ("street", "TEXT NOT NULL DEFAULT ''"),
    ("number", "TEXT NOT NULL DEFAULT ''"),
    ("complement", "TEXT NOT NULL DEFAULT ''"),
    ("district", "TEXT NOT NULL DEFAULT ''"),
    ("city", "TEXT NOT NULL DEFAULT ''"),
    ("state", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_same", "INTEGER NOT NULL DEFAULT 1"),
    ("delivery_zip", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_street", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_number", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_complement", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_district", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_city", "TEXT NOT NULL DEFAULT ''"),
    ("delivery_state", "TEXT NOT NULL DEFAULT ''"),
    ("notes", "TEXT NOT NULL DEFAULT ''"),
    ("marketing_consent", "INTEGER NOT NULL DEFAULT 0"),
    ("updated_at", "TEXT"),
)


def _missing_client_columns(conn):
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(clients)")}
    return [name for name, _definition in CLIENT_COLUMNS if name not in existing]


def _ensure_client_columns(conn):
    _ensure_columns(conn, "clients", CLIENT_COLUMNS)


# Dados comerciais da loja usados no cabeçalho dos comprovantes.
COMPANY_COLUMNS = (
    ("phone", "TEXT NOT NULL DEFAULT ''"),
    ("zip", "TEXT NOT NULL DEFAULT ''"),
    ("street", "TEXT NOT NULL DEFAULT ''"),
    ("number", "TEXT NOT NULL DEFAULT ''"),
    ("complement", "TEXT NOT NULL DEFAULT ''"),
    ("district", "TEXT NOT NULL DEFAULT ''"),
    ("city", "TEXT NOT NULL DEFAULT ''"),
    ("state", "TEXT NOT NULL DEFAULT ''"),
)


def _missing_company_columns(conn):
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(companies)")}
    return [name for name, _definition in COMPANY_COLUMNS if name not in existing]


def _ensure_company_columns(conn):
    _ensure_columns(conn, "companies", COMPANY_COLUMNS)


def _backup_tenant(conn, tenant_dir, key, suffix):
    backup_dir = os.path.join(tenant_dir, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    name = f"{key}-{stamp}-{suffix}.sqlite3"
    backup = _connect(os.path.join(backup_dir, name))
    try:
        conn.backup(backup)
    finally:
        backup.close()
    return name


def _backup_master(conn, master_path, suffix):
    backup_dir = os.path.join(os.path.dirname(master_path), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    name = f"master-{stamp}-{suffix}.sqlite3"
    backup = _connect(os.path.join(backup_dir, name))
    try:
        conn.backup(backup)
    finally:
        backup.close()
    return name



def _migrate_company_admin_role(conn, master_path):
    """Recria a tabela de usuários para aceitar o perfil ADMIN_LOJA."""
    table = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    if not table or "ADMIN_LOJA" in (table["sql"] or ""):
        return None

    backup_dir = os.path.join(os.path.dirname(master_path), "backups")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_name = f"master-{stamp}-pre-admin-loja.sqlite3"
    backup_path = os.path.join(backup_dir, backup_name)
    backup = sqlite3.connect(backup_path)
    try:
        conn.backup(backup)
    finally:
        backup.close()

    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE users_new (
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('ADMIN','ADMIN_LOJA','LOJA','VENDEDOR')),
                company_id INTEGER REFERENCES companies(id), active INTEGER NOT NULL DEFAULT 1,\n  pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0,
                totp_secret TEXT, totp_enabled INTEGER NOT NULL DEFAULT 0,
                totp_recovery_hashes TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            INSERT INTO users_new(id,name,email,password_hash,role,company_id,active,
                                  totp_secret,totp_enabled,totp_recovery_hashes,created_at)
            SELECT id,name,email,password_hash,role,company_id,active,
                   totp_secret,totp_enabled,totp_recovery_hashes,created_at FROM users
        """)
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
    if conn.execute("PRAGMA foreign_key_check").fetchall():
        raise RuntimeError("Falha ao migrar o perfil Admin Loja: chaves estrangeiras inválidas.")
    return backup_name


def init_master(app):
    conn = _connect(app.config["MASTER_DB"])
    try:
        conn.executescript(MASTER_SCHEMA)
        _ensure_columns(conn, "users", (
            ("totp_secret", "TEXT"),
            ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("totp_recovery_hashes", "TEXT"),
        ))
        backup_name = _migrate_company_admin_role(conn, app.config["MASTER_DB"])
        missing_company = _missing_company_columns(conn)
        if missing_company:
            if backup_name is None:
                conn.commit()
                backup_name = _backup_master(
                    conn, app.config["MASTER_DB"], "pre-company-fields"
                )
            _ensure_company_columns(conn)
            conn.execute(
                "INSERT INTO audit_log(user_id,company_id,action,detail) VALUES(NULL,NULL,?,?)",
                ("COMPANY_FIELDS_MIGRATION",
                 f"Colunas incluídas: {', '.join(missing_company)}. Cópia anterior: {backup_name}"),
            )
        # Garante coluna pwa_pedidos_ativo em bancos existentes (admin master controla o PWA por empresa)
        existing_pwa = {row["name"] for row in conn.execute("PRAGMA table_info(companies)")}
        if "pwa_pedidos_ativo" not in existing_pwa:
            if backup_name is None:
                conn.commit()
                backup_name = _backup_master(
                    conn, app.config["MASTER_DB"], "pre-pwa-pedidos"
                )
            conn.execute(
                "ALTER TABLE companies ADD COLUMN pwa_pedidos_ativo INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "INSERT INTO audit_log(user_id,company_id,action,detail) VALUES(NULL,NULL,?,?)",
                ("COMPANY_PWA_PEDIDOS_MIGRATION",
                 f"Coluna incluida: pwa_pedidos_ativo. Copia anterior: {backup_name}"),
            )
        # Garante colunas TOTP e LGPD em clientes_pwa (banco master existente)
        existing_clientes = {row["name"] for row in conn.execute("PRAGMA table_info(clientes_pwa)")}
        missing_cliente_cols = []
        for col_name, col_def in (
            ("totp_secret", "TEXT"),
            ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("totp_recovery_hashes", "TEXT"),
            ("lgpd_consent", "INTEGER NOT NULL DEFAULT 0"),
            ("lgpd_consent_at", "TEXT"),
        ):
            if col_name not in existing_clientes:
                missing_cliente_cols.append(col_name)
                conn.execute(f"ALTER TABLE clientes_pwa ADD COLUMN {col_name} {col_def}")
        if missing_cliente_cols:
            if backup_name is None:
                conn.commit()
                backup_name = _backup_master(
                    conn, app.config["MASTER_DB"], "pre-pwa-totp-lgpd"
                )
            conn.execute(
                "INSERT INTO audit_log(user_id,company_id,action,detail) VALUES(NULL,NULL,?,?)",
                ("CLIENTE_PWA_TOTP_LGPD_MIGRATION",
                 f"Colunas incluidas: {', '.join(missing_cliente_cols)}. Copia anterior: {backup_name}"),
            )
        # Garante a coluna de vinculo com o login Google em bancos existentes.
        if "google_sub" not in existing_clientes:
            if backup_name is None:
                conn.commit()
                backup_name = _backup_master(
                    conn, app.config["MASTER_DB"], "pre-pwa-google"
                )
            conn.execute("ALTER TABLE clientes_pwa ADD COLUMN google_sub TEXT")
            conn.execute(
                "INSERT INTO audit_log(user_id,company_id,action,detail) VALUES(NULL,NULL,?,?)",
                ("CLIENTE_PWA_GOOGLE_MIGRATION",
                 f"Coluna incluida: google_sub. Copia anterior: {backup_name}"),
            )
        _ensure_columns(conn, "auth_sessions", (("last_seen", "REAL"),))
        conn.commit()
    finally:
        conn.close()

def master_db():
    if "master_db" not in g:
        g.master_db = _connect(current_app.config["MASTER_DB"])
    return g.master_db

def tenant_path(db_key):
    if not isinstance(db_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", db_key):
        raise ValueError("Identificador da empresa inválido")
    return os.path.join(current_app.config["TENANT_DIR"], db_key + ".sqlite3")

def _ensure_payment_columns(conn):
    _ensure_columns(conn, "payments", (
        ("provider", "TEXT"),
        ("external_payment_id", "TEXT"),
        ("status", "TEXT NOT NULL DEFAULT 'APPROVED'"),
    ))


def _ensure_checkout_columns(conn):
    _ensure_columns(conn, "payment_checkouts", (
        ("order_id", "INTEGER REFERENCES orders(id)"),
        ("expires_at", "TEXT"),
    ))
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_payment_checkouts_pending_expires "
        "ON payment_checkouts(status, expires_at)"
    )
    # Triggers antigos não conheciam o prazo; recriá-los libera reservas
    # vencidas mesmo antes da rotina de expiração tocar no banco.
    conn.execute("DROP TRIGGER IF EXISTS products_stock_not_below_payment_reservations")
    conn.execute("DROP TRIGGER IF EXISTS cash_cannot_close_with_pending_payment")
    conn.execute("""
        CREATE TRIGGER products_stock_not_below_payment_reservations
        BEFORE UPDATE OF stock ON products
        WHEN NEW.stock < COALESCE((
            SELECT SUM(i.qty) FROM payment_checkout_items i
            JOIN payment_checkouts c ON c.id=i.checkout_id
            WHERE i.product_id=OLD.id AND c.status='PENDING'
              AND COALESCE(c.expires_at, datetime(c.created_at, '+30 minutes')) > datetime('now')
        ),0)
        BEGIN SELECT RAISE(ABORT, 'Estoque reservado para pagamento pendente.'); END
    """)
    conn.execute("""
        CREATE TRIGGER cash_cannot_close_with_pending_payment
        BEFORE UPDATE OF status ON cash_sessions
        WHEN NEW.status='CLOSED' AND EXISTS (
            SELECT 1 FROM payment_checkouts WHERE cash_id=OLD.id AND status='PENDING'
              AND COALESCE(expires_at, datetime(created_at, '+30 minutes')) > datetime('now')
        )
        BEGIN SELECT RAISE(ABORT, 'Há pagamentos pendentes neste caixa.'); END
    """)


def create_tenant(app, db_key):
    path = os.path.join(app.config["TENANT_DIR"], db_key + ".sqlite3")
    conn = _connect(path)
    try:
        conn.executescript(TENANT_SCHEMA)
        _ensure_client_columns(conn)
        _ensure_payment_columns(conn)
        _ensure_checkout_columns(conn)
        conn.commit()
    finally:
        conn.close()

def migrate_tenants(app):
    """Atualiza os bancos existentes e registra qualquer conversão de saldo."""
    from datetime import datetime
    from decimal import Decimal, ROUND_HALF_UP
    master = _connect(app.config["MASTER_DB"])
    try:
        companies = master.execute("SELECT db_key FROM companies").fetchall()
    finally:
        master.close()
    for company in companies:
        key = company["db_key"]
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", key):
            continue
        path = os.path.join(app.config["TENANT_DIR"], key + ".sqlite3")
        if not os.path.isfile(path):
            continue
        conn = _connect(path)
        try:
            existing_tables = {
                item["name"] for item in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            missing_order_tables = [
                table for table in ("orders", "order_items")
                if table not in existing_tables
            ]
            checkout_columns = {
                item["name"] for item in conn.execute("PRAGMA table_info(payment_checkouts)")
            }
            missing_checkout_order = (
                "payment_checkouts" in existing_tables and "order_id" not in checkout_columns
            )
            order_backup = None
            if existing_tables and (missing_order_tables or missing_checkout_order):
                # Encerra qualquer leitura pendente antes de copiar o banco.
                conn.commit()
                order_backup = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-orders"
                )
                conn.commit()
            # Garante tabelas PWA em bancos existentes com backup de seguranca
            # (clientes_pwa esta no master; so pedidos e itens ficam no tenant)
            pwa_tables = ("pedidos_pwa", "itens_pedido_pwa", "cupons", "avaliacoes_pedido")
            missing_pwa = [t for t in pwa_tables if t not in existing_tables]
            pwa_backup = None
            if missing_pwa:
                conn.commit()
                pwa_backup = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-pwa"
                )
                conn.commit()
            # Catálogo do PWA: foto do produto e grupos de complementos por produto.
            product_columns = {
                item["name"] for item in conn.execute("PRAGMA table_info(products)")
            }
            item_columns = {
                item["name"] for item in conn.execute("PRAGMA table_info(itens_pedido_pwa)")
            } if "itens_pedido_pwa" in existing_tables else set()
            missing_catalog_tables = [
                t for t in ("product_option_groups", "product_options")
                if t not in existing_tables
            ]
            missing_catalog_columns = (
                "image_path" not in product_columns
                or ("itens_pedido_pwa" in existing_tables and "opcoes_json" not in item_columns)
            )
            catalog_backup = None
            if missing_catalog_tables or missing_catalog_columns:
                conn.commit()
                catalog_backup = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-catalog-options"
                )
                conn.commit()
            conn.executescript(TENANT_SCHEMA)
            if missing_pwa:
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("PWA_TABLES_MIGRATION",
                     f"Tabelas incluídas: {', '.join(missing_pwa)}. "
                     f"Cópia anterior: {pwa_backup}"),
                )
            _ensure_columns(conn, "products", (("image_path", "TEXT NOT NULL DEFAULT ''"),))
            _ensure_columns(conn, "itens_pedido_pwa", (
                ("opcoes_json", "TEXT NOT NULL DEFAULT '[]'"),
            ))
            if missing_catalog_tables or missing_catalog_columns:
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("CATALOG_OPTIONS_MIGRATION",
                     "Foto e complementos por produto incluídos no catálogo. "
                     f"Cópia anterior: {catalog_backup}"),
                )
            _ensure_payment_columns(conn)
            _ensure_checkout_columns(conn)
            # Garante colunas de pagamento online em pedidos_pwa existentes
            _ensure_columns(conn, "pedidos_pwa", (
                ("payment_provider", "TEXT"),
                ("payment_external_id", "TEXT"),
                ("payment_status", "TEXT DEFAULT 'PENDING'"),
            ))
            # Tipo de consumo (na loja/entrega) e contato usado no pedido PWA.
            pedido_columns = {
                item["name"] for item in conn.execute("PRAGMA table_info(pedidos_pwa)")
            }
            missing_consumo_columns = [
                c for c in ("tipo_consumo", "cliente_nome", "cliente_telefone")
                if c not in pedido_columns
            ]
            consumo_backup = None
            if missing_consumo_columns:
                conn.commit()
                consumo_backup = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-tipo-consumo"
                )
                conn.commit()
            _ensure_columns(conn, "pedidos_pwa", (
                ("tipo_consumo", "TEXT NOT NULL DEFAULT 'ENTREGA'"),
                ("cliente_nome", "TEXT NOT NULL DEFAULT ''"),
                ("cliente_telefone", "TEXT NOT NULL DEFAULT ''"),
            ))
            if missing_consumo_columns:
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("TIPO_CONSUMO_MIGRATION",
                     f"Colunas incluídas: {', '.join(missing_consumo_columns)}. "
                     f"Cópia anterior: {consumo_backup}"),
                )

            # Status do PWA evoluiu para incluir aguardando/confirmação de pagamento.
            pedido_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='pedidos_pwa'"
            ).fetchone()
            pedido_sql = (pedido_sql["sql"] or "") if pedido_sql else ""
            needs_pwa_status_migration = (
                "pedidos_pwa" in existing_tables
                and "AGUARDANDO_PAGAMENTO" not in pedido_sql
            )
            pwa_status_backup = None
            if needs_pwa_status_migration:
                conn.commit()
                pwa_status_backup = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-pwa-status-pagamento"
                )
                conn.commit()
                conn.execute("PRAGMA foreign_keys=OFF")
                conn.executescript("""
CREATE TABLE IF NOT EXISTS pedidos_pwa_new (
 id INTEGER PRIMARY KEY, codigo TEXT NOT NULL UNIQUE, cliente_id INTEGER NOT NULL,
 status TEXT NOT NULL DEFAULT 'PENDENTE' CHECK(status IN ('PENDENTE','ACEITO','EM_PREPARACAO','PRONTO','ENTREGUE','AGUARDANDO_PAGAMENTO','PAGAMENTO_CONFIRMADO','CANCELADO')),
 total_cents INTEGER NOT NULL CHECK(total_cents>0),
 forma_pagamento_prevista TEXT NOT NULL DEFAULT '', endereco_entrega TEXT NOT NULL DEFAULT '',
 observacoes TEXT NOT NULL DEFAULT '', criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 payment_provider TEXT, payment_external_id TEXT, payment_status TEXT DEFAULT 'PENDING',
 tipo_consumo TEXT NOT NULL DEFAULT 'ENTREGA', cliente_nome TEXT NOT NULL DEFAULT '',
 cliente_telefone TEXT NOT NULL DEFAULT ''
);
INSERT INTO pedidos_pwa_new(
 id,codigo,cliente_id,status,total_cents,forma_pagamento_prevista,endereco_entrega,observacoes,
 criado_em,atualizado_em,payment_provider,payment_external_id,payment_status,
 tipo_consumo,cliente_nome,cliente_telefone
)
SELECT
 id,codigo,cliente_id,
 CASE WHEN status='ENTREGUE' THEN 'AGUARDANDO_PAGAMENTO' ELSE status END,
 total_cents,forma_pagamento_prevista,endereco_entrega,observacoes,
 criado_em,atualizado_em,payment_provider,payment_external_id,payment_status,
 COALESCE(tipo_consumo,'ENTREGA'),COALESCE(cliente_nome,''),COALESCE(cliente_telefone,'')
FROM pedidos_pwa;
DROP TABLE pedidos_pwa;
ALTER TABLE pedidos_pwa_new RENAME TO pedidos_pwa;
""")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("PWA_STATUS_PAGAMENTO_MIGRATION",
                     "Status PWA ampliado (aguardando/confirmação pagamento); ENTREGUE antigo migrado para AGUARDANDO_PAGAMENTO. "
                     f"Cópia anterior: {pwa_status_backup}"),
                )
            # Vendas unificadas (PDV + PWA) para dashboard/histórico.
            _ensure_columns(conn, "sales", (
                ("source", "TEXT NOT NULL DEFAULT 'PDV'"),
                ("origin_pwa_pedido_id", "INTEGER"),
                ("pwa_pedido_codigo", "TEXT NOT NULL DEFAULT ''"),
                ("pwa_cliente_nome", "TEXT NOT NULL DEFAULT ''"),
                ("pwa_cliente_telefone", "TEXT NOT NULL DEFAULT ''"),
                ("pwa_tipo_consumo", "TEXT NOT NULL DEFAULT ''"),
                ("pwa_forma_pagamento", "TEXT NOT NULL DEFAULT ''"),
            ))
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_sales_origin_pwa_pedido_id "
                "ON sales(origin_pwa_pedido_id) WHERE origin_pwa_pedido_id IS NOT NULL"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_sales_source_created_at "
                "ON sales(source, created_at)"
            )
            if missing_order_tables or missing_checkout_order:
                changes = []
                if missing_order_tables:
                    changes.append("tabelas " + ", ".join(missing_order_tables))
                if missing_checkout_order:
                    changes.append("payment_checkouts.order_id")
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("ORDERS_MIGRATION",
                     f"Incluído: {'; '.join(changes)}. "
                     f"Cópia anterior: {order_backup or 'banco novo'}"),
                )
            missing_client_columns = _missing_client_columns(conn)
            if missing_client_columns:
                conn.commit()
                backup_name = _backup_tenant(
                    conn, app.config["TENANT_DIR"], key, "pre-client-fields"
                )
                _ensure_client_columns(conn)
                conn.execute(
                    "INSERT INTO system_events(event, detail) VALUES(?,?)",
                    ("CLIENT_FIELDS_MIGRATION",
                     f"Colunas incluídas: {', '.join(missing_client_columns)}. "
                     f"Cópia anterior: {backup_name}"),
                )
            fractional = conn.execute(
                "SELECT id, stock, min_stock FROM products "
                "WHERE stock != CAST(stock AS INTEGER) OR min_stock != CAST(min_stock AS INTEGER)"
            ).fetchall()
            if fractional:
                backup_dir = os.path.join(app.config["TENANT_DIR"], "backups")
                os.makedirs(backup_dir, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                backup = _connect(os.path.join(backup_dir, f"{key}-{stamp}-pre-integer.sqlite3"))
                try:
                    conn.backup(backup)
                finally:
                    backup.close()
                for product in fractional:
                    old_stock, old_min = product["stock"], product["min_stock"]
                    stock = int(Decimal(str(old_stock)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    minimum = int(Decimal(str(old_min)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                    conn.execute("UPDATE products SET stock=?, min_stock=? WHERE id=?",
                                 (stock, minimum, product["id"]))
                    conn.execute("INSERT INTO system_events(event, detail) VALUES(?,?)",
                                 ("STOCK_INTEGER_MIGRATION",
                                  f"Produto {product['id']}: estoque {old_stock} → {stock}; mínimo {old_min} → {minimum}. Cópia anterior: {os.path.basename(backup)}"))
            conn.commit()
        finally:
            conn.close()

def tenant_db():
    if "tenant_db" not in g:
        company = session.get("company")
        if not company:
            raise RuntimeError("Empresa não selecionada")
        trusted = master_db().execute(
            "SELECT db_key FROM companies WHERE id=? AND active=1", (company.get("id"),)
        ).fetchone()
        if not trusted:
            raise RuntimeError("Empresa indisponível")
        g.tenant_db = _connect(tenant_path(trusted["db_key"]))
    return g.tenant_db

def close_dbs(_error=None):
    for key in ("tenant_db", "master_db"):
        conn = g.pop(key, None)
        if conn:
            conn.close()

def register_teardown(app):
    app.teardown_appcontext(close_dbs)

_LOG_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

def _clean_log_text(value, limit=500):
    """Remove caracteres de controle para impedir falsificação de registros (log injection)."""
    text = value if isinstance(value, str) else str(value)
    return _LOG_CONTROL.sub(" ", text)[:limit]

def _insert_audit(user_id, company_id, action, detail):
    master_db().execute(
        "INSERT INTO audit_log(user_id,company_id,action,detail) VALUES(?,?,?,?)",
        (user_id, company_id, _clean_log_text(action, 80), _clean_log_text(detail, 500)),
    )
    master_db().commit()

def write_audit(user_id, company_id, action, detail):
    """Auditoria com autor explícito, para fluxos sem sessão (webhooks)."""
    _insert_audit(user_id, company_id, action, detail)

def audit(action, detail=""):
    user = session.get("user", {})
    company = session.get("company") or {}
    try:
        _insert_audit(user.get("id"), company.get("id"), action, detail)
    except sqlite3.Error:
        master_db().rollback()
        # A venda/alteração já foi confirmada no banco da empresa. Não informar
        # falha de operação ao cliente e induzir uma segunda venda por este erro.
        current_app.logger.exception("Falha ao gravar auditoria: ação=%s usuário=%s empresa=%s", action, user.get("id"), company.get("id"))

