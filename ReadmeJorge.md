# Relatório de Mapeamento Estrutural — Projeto Elo-Gestao-Comercial

> Registro da análise da estrutura de diretórios, arquivos e propósito de cada componente do projeto.

---

## 1. Visão Geral do Projeto

Trata-se de uma **aplicação web em Python/Flask** (README.md), descrita internamente como **"Plift Sys"**, voltada à **gestão comercial de pequenas lojas do tipo MEI**. O sistema adota arquitetura **multi-tenant baseada em SQLite**: um banco "master" centraliza identidades (usuários/empresas) e cada empresa recebe um arquivo `.sqlite3` próprio. Funcionalmente cobre **PDV, controle de estoque, caixa, financeiro, catálogo (produtos/clientes/fornecedores), administração de empresas/usuários e suporte técnico**, com forte foco em segurança (hash de senha, CSRF, CSP, sessões revogáveis, isolamento entre empresas). O backend usa a **Application Factory** (`create_app`) + **Blueprints** organizados por domínio, com a lógica de negócio isolada em uma camada de `services/`. O frontend é composto por templates **Jinja2 + Bootstrap** (via CDN) e JavaScript vanilla mínimo para o PDV. Está pronto para uso local no Windows (`app.py`) e em produção Linux via Gunicorn (`wsgi.py`).

---

## 2. Árvore de Diretórios

*(Representação do código-fonte. Pastas geradas/efêmeras como `.venv/` e `__pycache__/` estão marcadas, mas não expandidas.)*

```text
Elo-Gestao-Comercial/
├── .venv/                              # Ambiente virtual Python (dependências instaladas)
│   ├── Lib/site-packages/              # Flask, Jinja2, Werkzeug, MarkupSafe, Click, blinker, itsdangerous, pip
│   └── Scripts/                        # python.exe, pip.exe, flask.exe, activate.*
│
├── app/                                # Pacote principal da aplicação (Blueprints + regras)
│   ├── services/                       # Camada de serviços / regras de negócio reutilizáveis
│   │   ├── accounts.py                 # Criação de admin/usuários, hashing de senha
│   │   ├── common.py                   # Helpers/validações compartilhadas
│   │   ├── money.py                    # Formatação e cálculos monetários (fmt)
│   │   └── stock.py                    # Regras de estoque / unidades inteiras
│   ├── __init__.py                     # Application Factory (create_app), config e security headers
│   ├── admin.py                        # Blueprint: empresas e usuários
│   ├── auth.py                         # Blueprint: login e logout
│   ├── cash.py                         # Blueprint: abertura/movimentos/fechamento de caixa
│   ├── catalog.py                      # Blueprint: produtos, clientes, fornecedores e estoque
│   ├── db.py                           # Esquemas SQLite (master/tenant), conexões e migrações
│   ├── finance.py                      # Blueprint: contas a pagar/receber e faturamento
│   ├── main.py                         # Blueprint: dashboard e rotas base
│   ├── sales.py                        # Blueprint: PDV, pagamentos, histórico e estornos
│   ├── security.py                     # CSRF e controle de sessão/perfil
│   └── support.py                      # Blueprint: técnicos e link do Remotely
│
├── instance/                           # Dados locais persistentes e sensíveis (fora do Git)
│   ├── companies/                      # Bancos SQLite por empresa
│   │   └── loja_495ea7925b19d6f1bd22cd39.sqlite3
│   ├── master.sqlite3                  # Banco master (empresas/usuários/sessões/auditoria)
│   └── secret.key                      # Chave de assinatura gerada automaticamente
│
├── scripts/                            # Utilitários de linha de comando
│   └── backup.py                       # Backup consistente dos arquivos SQLite
│
├── static/                             # Assets estáticos servidos diretamente
│   ├── app.css                         # Estilos complementares
│   ├── pos.js                          # Comportamento do PDV (front-end)
│   └── receipt.js                      # Impressão do comprovante
│
├── templates/                          # Telas Jinja2/Bootstrap
│   ├── base.html                       # Layout base (herança de templates)
│   ├── cash.html                       # Caixa
│   ├── catalog.html                    # Catálogo de produtos
│   ├── companies.html                  # Lista de empresas (admin master)
│   ├── company_form.html               # Cadastro/edição de empresa
│   ├── dashboard.html                  # Painel principal
│   ├── finance.html                    # Financeiro
│   ├── history.html                    # Histórico de vendas
│   ├── login.html                      # Tela de login
│   ├── pos.html                        # PDV
│   ├── receipt.html                    # Comprovante não fiscal
│   ├── support.html                    # Suporte técnico
│   └── users.html                      # Gestão de usuários
│
├── tests/                              # Testes automatizados (unittest)
│   └── test_security.py                # CSRF, sessões, isolamento multi-tenant, backup, etc.
│
├── .env.example                        # Referência de variáveis de ambiente (não é carregado automaticamente)
├── .gitignore                          # Regras de exclusão Git
├── README.md                           # Documentação de instalação, uso e manutenção
├── app.py                              # Entrypoint de desenvolvimento (127.0.0.1:8000)
├── requirements.txt                    # Dependências (Flask, Werkzeug, Jinja2, gunicorn)
└── wsgi.py                             # Entrypoint de produção (Gunicorn: wsgi:app)
```

> Observação: existem pastas `__pycache__/` dentro de `app/`, `app/services/`, `scripts/` e `tests/`, contendo bytecode `.pyc` (Python 3.14). São artefatos gerados automaticamente.

---

## 3. Dicionário de Pastas e Componentes

### Raiz do projeto

| Item | Papel |
|------|-------|
| `app.py` | Entrada de **desenvolvimento local**; sobe o servidor em `127.0.0.1:8000`. |
| `wsgi.py` | Entrada de **produção** para Gunicorn (`wsgi:app`). |
| `requirements.txt` | Dependências fixadas (Flask 3.x, Werkzeug, Jinja2, gunicorn condicional a Linux). |
| `.env.example` | Modelo das variáveis `FLASK_SECRET_KEY`, `COOKIE_SECURE`, `TRUSTED_HOSTS`. |
| `.gitignore` | Exclui venv, `instance/`, bytecode e `.env`. |
| `README.md` | Documentação técnica e operacional. |

### `app/` — núcleo da aplicação (pacote Flask)

| Item | Papel |
|------|-------|
| `__init__.py` | `create_app()`: configuração, registro dos blueprints, CSP/headers de segurança e comando CLI `create-admin`. |
| `db.py` | Esquemas `MASTER_SCHEMA`/`TENANT_SCHEMA`, conexões `g`, migração de tenants e auditoria. |
| `security.py` | Proteção CSRF e controle de sessão/perfil. |
| `auth.py` / `admin.py` / `catalog.py` / `sales.py` / `cash.py` / `finance.py` / `support.py` / `main.py` | Blueprints por domínio (login, empresas/usuários, catálogo/estoque, PDV/vendas, caixa, financeiro, suporte, dashboard). |
| `services/` | Regras reutilizáveis: `accounts.py` (contas), `money.py` (dinheiro), `stock.py` (estoque), `common.py` (helpers). |

### `instance/` — dados persistentes (excluídos do Git)

| Item | Papel |
|------|-------|
| `master.sqlite3` | Empresas, usuários, sessões, tentativas de login e auditoria. |
| `companies/*.sqlite3` | Banco isolado por empresa (id aleatório para não expor o nome como caminho). |
| `secret.key` | Chave de assinatura gerada automaticamente (48 bytes). |

### Demais pastas

| Pasta | Papel |
|-------|-------|
| `static/` | CSS e JS servidos ao navegador (`app.css`, `pos.js`, `receipt.js`). |
| `templates/` | Telas Jinja2 com herança via `base.html`. |
| `tests/` | Testes `unittest` de segurança e regras (criam bancos temporários). |
| `scripts/` | Utilitário `backup.py` para backup consistente dos SQLite. |
| `.venv/` | Ambiente virtual isolado (não versionado). |

---

## 4. Observações e Recomendações

1. **`.gitignore` com regras redundantes** — `.gitignore` declara `instance/*.sqlite3`, `instance/secret.key` e, na linha seguinte, `instance/`. A terceira regra já cobre as duas primeiras. Funciona, mas é redundante.

2. **Divergência de nomenclatura** — a pasta chama-se **Elo-Gestao-Comercial**, mas o `README.md` intitula o produto **"Plift Sys"**. Convém alinhar o nome para evitar confusão em documentação e deploy.

3. **`app/services/` sem `__init__.py`** — as demais pastas do pacote são explícitas, mas `services/` funciona como *namespace package* implícito (Python 3). Funciona, porém é inconsistente com o padrão `app/` — recomenda-se adicionar `__init__.py` vazio para uniformidade.

4. **Documentação levemente defasada** — a seção "Estrutura para manutenção" do README lista `app/services/` de forma genérica e **não menciona `common.py`** individualmente. Nada crítico, mas vale manter a árvore do README sincronizada.

5. **Dois entrypoints quase idênticos (`app.py` e `wsgi.py`)** — não é duplicação indevida: o primeiro é para desenvolvimento (com `app.run`), o segundo expõe `app` ao Gunicorn. Mantenha ambos.

6. **Artefatos de bytecode no repositório local** — há pastas `__pycache__/` com `.pyc` (Python 3.14) em `app/`, `app/services/`, `scripts/` e `tests/`. Já ignoradas pelo Git (`.pyc` e `__pycache__/`), portanto inofensivas, mas você pode limpá-las se quiser um diretório mais enxuto.

7. **Boas práticas já corretas (sem ação necessária)** — `instance/` (bancos + `secret.key`) devidamente fora do versionamento; isolamento multi-tenant com identificadores aleatórios; ausência de `.env` real (apenas o `.example`); validações críticas reforçadas no SQLite via *triggers* em `db.py`.

---

# Diagrama de Fluxo de Dados — Blueprints

Baseado na leitura de `app/__init__.py`, `app/security.py`, `app/db.py`, `app/services/common.py` e dos 8 blueprints.

## 5. Fluxo Macro de uma Requisição

```text
[Navegador]
    │  HTTP (form / JSON / GET)
    ▼
┌──────────────────────────────────────────────────────────────┐
│  app.before_request → security.csrf_protect()                │
│   • GET/HEAD/OPTIONS → apenas gera/lê csrf_token             │
│   • Demais métodos  → valida Origin/Referer + csrf_token     │
└──────────────────────────────────────────────────────────────┘
    │  (autorizado)
    ▼
┌──────────────────────────────────────────────────────────────┐
│  Blueprint (rota)                                            │
│   @require_login  → security._refresh_session_identity()     │  revalida user+auth_token no MASTER
│   @roles_required → checa papel (ADMIN/LOJA/VENDEDOR)        │
│   @company_required → garante empresa ativa na sessão        │  revalida company no MASTER
└──────────────────────────────────────────────────────────────┘
    │
    ├──► services/  (money.cents · stock.whole_units · common.row/rows · accounts.*)
    │
    ├──► db.master_db()  ──►  instance/master.sqlite3    (identidades, sessões, auditoria)
    └──► db.tenant_db()  ──►  instance/companies/<db_key>.sqlite3  (dados operacionais)
    │
    ▼
[Jinja2/Bootstrap → HTML]  ou  [jsonify → JSON]
```

### Camadas de dados (`db.py`)

```text
                    ┌───────────────────────────┐
   master_db() ───► │ master.sqlite3            │
                    │ companies · users ·       │
                    │ auth_sessions ·           │
                    │ login_attempts · audit_log│
                    └───────────────────────────┘
                                 ▲ valida vínculo/ativo (session["company"])
                                 │
                    ┌────────────┴──────────────┐
   tenant_db() ───► │ companies/<db_key>.sqlite3│
                    │ products · clients ·      │
                    │ suppliers · sales ·       │
                    │ sale_items · payments ·   │
                    │ cash_sessions · cash_moves│
                    │ financial_entries ·       │
                    │ stock_moves · support_*   │
                    └───────────────────────────┘
```

## 6. Fluxo por Blueprint

```text
┌── auth_bp  (sem prefixo) ────────────────────────────────────────┐
│  "/" , "/login" (GET/POST) ─► accounts.authenticate()            │
│      └─► MASTER (users, login_attempts)                          │
│      └─► security.revoke_login_session() + start_login_session() │
│      └─► grava session[user|company|auth_token]                  │
│      └─► redireciona: VENDEDOR→sales.pos | demais→main.dashboard │
│  "/logout" (POST) ─► revoke_login_session() + session.clear()    │
└──────────────────────────────────────────────────────────────────┘

┌── main_bp ───────────────────────────────────────────────────────┐
│  "/dashboard" (GET)  [require_login, ADMIN|LOJA]                 │
│      └─► TENANT: sales, financial_entries, products, sale_items  │
│      └─► session.company.annual_limit_cents                      │
│      └─► render dashboard.html                                   │
└──────────────────────────────────────────────────────────────────┘

┌── admin_bp  (/admin) ────────────────────────────────────────────┐
│  "/companies" (GET)              [ADMIN]  ─► MASTER companies+users│
│  "/companies/new" (GET/POST)     [ADMIN]  ─► accounts.create_company()│
│        └─► TENANT: cria <db_key>.sqlite3 + registra em MASTER     │
│        └─► accounts.add_user() (opcional)  ─► MASTER users        │
│  "/companies/<id>/select" (POST) [ADMIN]  ─► session[company]     │
│  "/companies/<id>/toggle" (POST) [ADMIN]  ─► MASTER companies     │
│        └─► revoga auth_sessions da empresa                        │
│  "/users" (GET/POST)             [ADMIN|LOJA] ─► MASTER users      │
│  "/users/<id>/toggle" (POST)     [ADMIN|LOJA] ─► MASTER users     │
│        └─► revoga auth_sessions do usuário                        │
└──────────────────────────────────────────────────────────────────┘

┌── catalog_bp  (sem prefixo) ─────────────────────────────────────┐
│  "/products" (GET)               [ADMIN|LOJA] ─► TENANT products  │
│  "/products/save" (POST)         [ADMIN|LOJA] ─► products         │
│        └─► stock_moves (AJUSTE/ENTRADA)   [BEGIN IMMEDIATE]       │
│  "/products/<pid>/stock" (POST)  [ADMIN|LOJA] ─► products/stock_moves│
│  "/products/<pid>/deactivate"    [ADMIN|LOJA] ─► products.active=0│
│  "/clients" · "/clients/save"    [ADMIN|LOJA] ─► TENANT clients    │
│  "/suppliers" · "/suppliers/save"[ADMIN|LOJA] ─► TENANT suppliers  │
│  "/<kind>/<pid>/deactivate"      [ADMIN|LOJA] ─► clients|suppliers │
│      validações: money.cents() · stock.whole_units()               │
└──────────────────────────────────────────────────────────────────┘

┌── sales_bp  (/sales) ────────────────────────────────────────────┐
│  "/preview" (POST JSON) [ADMIN|LOJA|VENDEDOR]                    │
│      └─► TENANT: products  → recálculo de subtotal/total no server│
│      └─► jsonify {items, subtotal, total}                         │
│  "/"  (GET, PDV)         ─► TENANT: products, clients, cash_sessions│
│  "/complete" (POST)      ─► [BEGIN IMMEDIATE]                     │
│      └─► TENANT: sales + sale_items + payments                    │
│      └─► baixa em products.stock + stock_moves (VENDA)            │
│      └─► db.audit("SALE_COMPLETED")  ─► MASTER audit_log           │
│  "/history" (GET)        ─► TENANT: sales (+clients)               │
│  "/<id>/receipt" (GET)   ─► TENANT: sales/sale_items/payments      │
│  "/<id>/cancel" (POST)   ─► [BEGIN IMMEDIATE]                      │
│      └─► sales→CANCELLED + estorno em products.stock              │
│      └─► stock_moves (ESTORNO) + cash_moves (SANGRIA)             │
│      └─► financial_entries (SAIDA) + audit("SALE_CANCELLED")       │
└──────────────────────────────────────────────────────────────────┘

┌── cash_bp  (/cash) ──────────────────────────────────────────────┐
│  "/" (GET)       [ADMIN|LOJA] ─► cash_sessions/cash_moves          │
│  "/open" (POST)  ─► cash_sessions (INSERT)  + audit                │
│  "/move" (POST)  ─► cash_moves (SUPRIMENTO|SANGRIA) + audit        │
│  "/close" (POST) ─► lê payments+cash_moves → calcula esperado      │
│      └─► cash_sessions→CLOSED + audit("CASH_CLOSED")               │
└──────────────────────────────────────────────────────────────────┘

┌── finance_bp  (/finance) ────────────────────────────────────────┐
│  "/" (GET)          [ADMIN|LOJA] ─► financial_entries + sales      │
│  "/save" (POST)     ─► financial_entries (ENTRADA|SAIDA) + audit   │
│  "/<id>/pay" (POST) ─► financial_entries.paid_at                   │
└──────────────────────────────────────────────────────────────────┘

┌── support_bp  (/support) ────────────────────────────────────────┐
│  "/" (GET)          [ADMIN|LOJA] ─► support_contacts               │
│  "/save" (POST)     ─► support_contacts (valida URL HTTPS Remotely)│
│  "/<id>/deactivate" ─► support_contacts.active=0                   │
└──────────────────────────────────────────────────────────────────┘
```

## 7. Mermaid (para renderização em ferramentas de diagrama)

```mermaid
flowchart TD
  B[Navegador] --> CSRF[csrf_protect<br/>before_request]
  CSRF --> DEC{require_login + roles_required + company_required}
  DEC -->|OK| BP[Blueprint]
  DEC -->|falha| LOGIN[redirect auth.login / 403]

  BP --> SVC[services/<br/>money · stock · common · accounts]
  BP -->|identidade/sessão| MASTER[(master.sqlite3)]
  BP -->|dados operacionais| TENANT[(companies/db_key.sqlite3)]

  subgraph Blueprints
    AUTH[auth_bp]
    MAIN[main_bp]
    ADMIN[admin_bp]
    CAT[catalog_bp]
    SALES[sales_bp]
    CASH[cash_bp]
    FIN[finance_bp]
    SUP[support_bp]
  end

  AUTH --> MASTER
  MAIN --> TENANT
  ADMIN --> MASTER
  ADMIN -->|provisiona| TENANT
  CAT --> TENANT
  SALES --> TENANT
  SALES -->|audit| MASTER
  CASH --> TENANT
  FIN --> TENANT
  SUP --> TENANT

  BP --> OUT[HTML Jinja2 / JSON]
```

## 8. Pontos de Atenção Observados

1. **Isolamento de dados garantido em 2 camadas** — `_refresh_session_identity()` revalida `auth_token`+`active` no MASTER a cada requisição protegida, e `company_required` reconfere a empresa antes de tocar no TENANT. A query de TENANT nunca recebe `company_id` do cliente: usa só `session["company"]["id"]` → `db_key` confiável (`db.py`). Boa defesa contra IDOR.

2. **Escrita transacional** — `sales.complete`, `sales.cancel`, `cash.*` e `catalog.*` usam `BEGIN IMMEDIATE` + `rollback()` em erro, evitando venda parcial/estoque inconsistente.

3. **Admin master sem empresa fixa** — `admin_bp` opera no MASTER; só após `/companies/<id>/select` o ADMIN ganha `session["company"]` e passa a alcançar o TENANT. Fluxo intencional, não é furo.

4. **Inconsistência de estilo corrigida na refatoração** — `finance.py` usava `__import__('flask').session` inline; agora importa `session` normalmente.

5. **`catalog._list()` monta SQL com f-string** (`catalog.py`) — o `table` vem de valores fixos internos ("products"/"clients"/"suppliers"), não do usuário, então não há injeção hoje. Vale registrar como cuidado caso o helper seja reutilizado com entrada dinâmica.

---

*Registro gerado a partir do mapeamento estrutural do projeto. Documento apenas de referência — não altera o código-fonte.*

---
---

# Relatório de Auditoria e Correções de Segurança (SecDevOps)

> Registro das vulnerabilidades encontradas na auditoria (OWASP Top 10) e das correções aplicadas ao código.
> Resultado final: **0 Críticas · 1 Alta · 6 Médias · 7 Baixas** = 14 achados, **todos corrigidos**.
> Verificados como já corretos (sem achado): ausência de SQL Injection explorável, XSS refletido/armazenado e Command Injection.

## 9. Resumo dos Achados

| ID | Gravidade | Título | Arquivos alterados |
|----|-----------|--------|--------------------|
| A1 | **Alta** | Escopo do bloqueio de login e confiança indevida em `X-Forwarded-For` | `app/__init__.py`, `app/services/accounts.py`, `.env.example` |
| M1 | Média | Permissões do diretório `instance/` e do `secret.key` | `app/__init__.py` |
| M2 | Média | Ausência de segundo fator (MFA/TOTP) | `app/services/totp.py` (novo), `app/db.py`, `app/services/accounts.py`, `app/auth.py`, `templates/security.html` (novo), `templates/login.html`, `templates/base.html` |
| M3 | Média | Sessão sem expiração por inatividade | `app/security.py`, `app/db.py` |
| M4 | Média | Falha de autorização por função (LOJA podia criar/admin. gestão) | `app/admin.py`, `templates/users.html` |
| M5 | Média | Política de senha fraca (sem checagem de previsibilidade) | `app/services/accounts.py` |
| M6 | Média | Cookie de sessão sem `Secure` fora de loopback | `app/__init__.py`, `.env.example` |
| B1 | Baixa | Sessão Flask client-side (dados legíveis no cookie) | `app/sessions.py` (novo), `app/db.py`, `app/__init__.py`, `app/auth.py` |
| B2 | Baixa | Montagem de SQL por f-string em `catalog._list` (latente) | `app/catalog.py` |
| B3 | Baixa | Log injection na trilha de auditoria | `app/db.py` |
| B4 | Baixa | CSP com `'unsafe-inline'` em `style-src` | `app/__init__.py`, `templates/dashboard.html`, `templates/finance.html`, `templates/pos.html`, `static/app-dynamic.js` (novo), `static/app.css` |
| B5 | Baixa | Mensagem de erro revelava e-mail já cadastrado | `app/admin.py` |
| B6 | Baixa | Falta de limitação de requisições na rota de login | `app/security.py`, `app/auth.py` |
| B7 | Baixa | Validação frouxa do endereço do Remotely | `app/support.py` |

## 10. Detalhamento das Alterações por Arquivo (por Etapa)

### Etapa 1 — Infraestrutura e configuração

**`app/__init__.py`**
- **A1**: importa `ProxyFix` e só aplica `ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)` quando `TRUST_PROXY=1`. Antes, cabeçalhos `X-Forwarded-*` podiam ser forjados pelo cliente para falsificar o IP e escapar do bloqueio de tentativas.
- **M1**: aplica `os.chmod(directory, 0o700)` em `instance_path` e em `TENANT_DIR` (somente em POSIX), restringindo a leitura de segredos e bancos.
- **M6**: `SESSION_COOKIE_SECURE` agora é *fail-closed* — calcula `local_only` a partir de `TRUSTED_HOSTS`; fora de loopback o padrão passa a exigir HTTPS, e `COOKIE_SECURE` sempre pode forçar o valor.
- **B4**: `Content-Security-Policy` deixa de usar `'unsafe-inline'` em `style-src` e passa a incluir `upgrade-insecure-requests`.

**`app/services/accounts.py`**
- **A1**: reescrita de `_login_identity_key(kind, value)`; o bloqueio de conta passa a usar **apenas o e-mail** (`account_key`), de modo que tentativas distribuídas (vários IPs, mesma conta) continuem barradas. O IP é limitado separadamente (`ip_key`) contra varredura de muitas contas. Ambos são limpos no login bem-sucedido.

**`.env.example`**
- Documenta `COOKIE_SECURE` e a nova variável `TRUST_PROXY` (com aviso para usá-la apenas atrás de proxy/túnel confiável).

### Etapa 2 — Autenticação e sessão

**`app/services/totp.py`** *(novo)* — TOTP RFC 6238 apenas com a biblioteca padrão: `new_secret()`, `code_at()`, `verify()` (usando `hmac.compare_digest`) e `provisioning_uri()`. Sem dependências externas.

**`app/db.py`**
- **M2**: `users` ganha `totp_secret TEXT` e `totp_enabled INTEGER NOT NULL DEFAULT 0`.
- **M3**: `auth_sessions` ganha `last_seen REAL`.
- **B1**: nova tabela `web_sessions(sid_hash TEXT PRIMARY KEY, payload TEXT NOT NULL, expires_at REAL NOT NULL, created_at REAL NOT NULL)` + índice `ix_web_sessions_expires`.
- Novo helper `_ensure_columns(conn, table, columns)` aplica `ALTER TABLE` em bancos já existentes (chamado em `init_master` para `users` e `auth_sessions`), garantindo migração não destrutiva.

**`app/services/accounts.py`**
- **M2**: `authenticate(email, password, otp_code="")` inclui `totp_secret,totp_enabled` no SELECT e valida `totp.verify(...)` quando o segundo fator está habilitado.
- **M5**: `COMMON_PASSWORDS` e `valid_password(password, email=None)` — exige 12+ caracteres, mínimo de 6 caracteres distintos, ao menos 3 classes (minúsculas/maiúsculas/números/símbolos) e proíbe a senha conter o e-mail.
- Novas funções `totp_state()`, `enable_totp()`, `disable_totp()`.

**`app/security.py`**
- **M3**: `IDLE_TIMEOUT_SECONDS = 30*60`; `_refresh_session_identity()` lê `a.last_seen`, encerra a sessão por inatividade e atualiza `last_seen` a cada requisição. `start_login_session()` grava `last_seen` no `INSERT`.
- **B6**: `LOGIN_RATE_WINDOW_SECONDS`, `LOGIN_RATE_MAX_REQUESTS`, `rate_limit()` (janela deslizante em memória, com lock) e `login_throttled()` (desativado em `TESTING`).

**`app/auth.py`** — reescrito:
- **B6**: login chama `login_throttled(request.remote_addr)` antes de gastar CPU verificando a senha.
- **M2**: repassa o campo `otp` ao `authenticate`.
- **B1**: substitui `session.clear()` por `session.rotate()` no login (evita *session fixation*).
- Nova rota `/seguranca` (`security_2fa`) com ações `start`/`confirm`/`disable`, usando `totp_pending` na sessão.

**`app/sessions.py`** *(novo)* — **B1**: `ServerSideSession` e `ServerSideSessionInterface`. O cookie passa a carregar apenas um `sid` opaco; o conteúdo vive em `web_sessions`, indexado por hash SHA-256 do sid. Inclui rotação de sid, purga periódica de expirados, limite de tamanho (`MAX_SESSION_BYTES = 32 KB`) e validação do formato do sid.

**`templates/security.html`** *(novo)* — página de cadastro/gestão do 2FA, exibindo segredo e `provisioning_uri` durante a configuração.
**`templates/login.html`** — campo `otp` (6 dígitos, `autocomplete="one-time-code"`).
**`templates/base.html`** — link de navegação "Segurança" (`auth.security_2fa`) em `CONTA`; passa a incluir `static/app-dynamic.js`.

### Etapa 3 — Autorização

**`app/admin.py`**
- **M4**: em `users()`, um gestor `LOJA` não pode criar perfil diferente de `VENDEDOR`; a view recebe `allow_loja=user["role"] != "LOJA"`. Em `toggle_user()`, o `LOJA` só altera usuários `role='VENDEDOR'` da própria empresa (uso de `rowcount`).
- **B5**: mensagem genérica "Não foi possível concluir o cadastro com os dados informados." ao tentar e-mail já existente (antes confirmava a existência da conta).
- Auditoria `USER_CREATED` / `USER_TOGGLED` adicionada.

**`templates/users.html`** — a opção `<option value="LOJA">` só é renderizada quando `allow_loja` é verdadeiro.

### Etapa 4 — Higiene de dados e código

**`app/catalog.py`** — **B2**: `_ALLOWED_TABLES = {"products","clients","suppliers"}` e helper `_table(name)`, aplicado em `_list`, `_contact_post` e `contact_deactivate`, eliminando a montagem de SQL por f-string com nome de tabela.
**`app/db.py`** — **B3**: `_clean_log_text(value, limit)` remove caracteres de controle (`[\x00-\x1f\x7f]`); `audit()` sanitiza `action` (80) e `detail` (500).
**`app/support.py`** — **B7**: validação do Remotely passa a exigir HTTPS, hostname DNS simples (`re.fullmatch(r"[A-Za-z0-9.-]+", ...)`), presença de ponto no host e ausência de credenciais na URL.
**`templates/dashboard.html` / `finance.html` / `pos.html`** — estilos inline convertidos para `data-width`/`data-height` e classe `.pos-qty-col`, compatibilizando com a CSP sem `'unsafe-inline'`.
**`static/app-dynamic.js`** *(novo)* — aplica `[data-width]`/`[data-height]` via JS, substituindo os `style` inline removidos.
**`static/app.css`** — adiciona `.pos-qty-col { width: 130px; }`.

## 11. Validação

- Suíte de regressão: `python -m unittest discover -s tests -v` → **19 testes, todos OK**.
- Migração verificada em banco existente: tabela `web_sessions`, colunas `totp_secret`/`totp_enabled` em `users` e `last_seen` em `auth_sessions` criadas sem recriar os bancos.
- Cabeçalho CSP confirmado sem `'unsafe-inline'` em `style-src`; `upgrade-insecure-requests` passa a ser aplicado **somente sob HTTPS** (`SESSION_COOKIE_SECURE=1`); rota `/seguranca` registrada.

## 12. Login em duas etapas (2FA)

O 2FA deixou de ser um campo opcional na tela inicial e passou a ser uma **segunda etapa obrigatória** do login.

**`app/auth.py`**
- `login()` valida apenas e-mail + senha. Se o usuário tiver 2FA ativo, `authenticate()` devolve `"2FA_REQUIRED"`, o e-mail é guardado em `session["pre_auth_user"]` e a resposta renderiza `login_2fa.html` — **sem** criar sessão autenticada.
- Nova rota `POST /login/2fa` (`login_2fa`) valida o OTP para o e-mail em `pre_auth_user`.
- `_complete_login(user, company)` centraliza o encerramento da sessão anterior, `session.rotate()` (anti-fixation) e o redirecionamento final (`sales.pos` para `VENDEDOR`, `main.dashboard` para os demais).

**`app/services/accounts.py`**
- `authenticate(email, password, otp_code=None, is_2fa_stage=False)`: a senha só é conferida na primeira etapa; o TOTP só é conferido quando `totp_enabled` — restrito à segunda etapa (ou ao login direto de quem não usa 2FA).

**`templates/login_2fa.html`** *(novo)* — tela de verificação, com exibição dos números de conferência no padrão *number matching* e campo `otp` de 6 dígitos.
**`templates/login.html`** — campo `otp` removido da tela inicial (agora pertence à segunda etapa).
**`templates/security.html`** — exibe o QR Code de configuração (SVG gerado no servidor) e mantém o segredo manual como alternativa.

### Defeitos encontrados e corrigidos nesta etapa

- **CSP bloqueava o QR Code**: a primeira tentativa carregava `qrcodejs` de `cdnjs.cloudflare.com` (ausente em `script-src`), usava script *inline* (bloqueado sem `'unsafe-inline'`/nonce) e referenciava um elemento `#qrcode` inexistente. Substituída pela geração no servidor (abaixo).
- **`upgrade-insecure-requests` incondicional** em `app/__init__.py`: sob HTTP o navegador reescreveria as requisições para HTTPS (inexistente), inviabilizando o acesso por IP/porta. Passou a ser condicional a `SESSION_COOKIE_SECURE`.

### QR Code de configuração (gerado no servidor)

O QR para o Microsoft Authenticator escanear é desenhado **no servidor**, sem CDN e sem script no cliente, mantendo o CSP intacto e sem expor o segredo a terceiros.

**`requirements.txt`** — adicionado `qrcode>=8.0,<9` (Python puro, sem dependências de sistema).
**`app/services/totp.py`** — nova função `provisioning_qr_svg(secret, email, issuer)`, que codifica o `otpauth://` em **SVG** (`qrcode.image.svg.SvgPathImage`) e devolve o markup como texto. O SVG contém apenas dados de `<path>` — o URI é convertido em geometria, não em texto — e é embutido inline, o que o CSP permite (não é script nem `data:` URI).
**`app/auth.py`** — `security_2fa` calcula `qr_svg` quando há segredo pendente e o repassa ao template.
**`templates/security.html`** — o SVG é exibido dentro de `.qr-box`, com o segredo manual como alternativa logo abaixo.
**`static/app.css`** — `.qr-box svg { width: 200px; height: 200px; }` (o tamanho vem do CSS porque o atributo `style` inline é bloqueado pela CSP).

## 13. Publicação para acesso externo (HTTP)

**`requirements.txt`** — adicionado `waitress>=3.0,<4; sys_platform == 'win32'` (equivalente Windows do `gunicorn`), substituindo o servidor de desenvolvimento do Flask.

Comando de execução (PowerShell, na raiz do projeto):

```powershell
$env:TRUSTED_HOSTS='206.42.16.224,10.0.0.5,localhost,127.0.0.1'
$env:COOKIE_SECURE='0'
$env:TRUST_PROXY='0'
.\.venv\Scripts\waitress-serve.exe --host=0.0.0.0 --port=8000 wsgi:app
```

Passos de infraestrutura (fora do código):

1. **Firewall do Windows** — requer PowerShell como **Administrador**:
   `New-NetFirewallRule -DisplayName "Plift Sys 8000 (HTTP)" -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow -Profile Any -RemoteAddress Any`
2. **Roteador** — encaminhar TCP 8000 externo para `10.0.0.5:8000` (a máquina está atrás de NAT).

Acesso: `http://206.42.16.224:8000`

> Aviso: em HTTP a senha e o código 2FA trafegam **sem criptografia**. Recomenda-se TLS (HTTPS) antes de qualquer uso com dados reais.

*Registros de auditoria e correções — documento de referência do trabalho de SecDevOps.*

## 14. Planejamento — Integração de Formas de Pagamento via Gateway

> **Estado em 19/10/2026: primeira implementação concluída para checkout online hospedado. Ainda requer configuração de chaves, cadastro dos webhooks nos provedores e testes de sandbox por conta antes de uso real.**

### Escopo implementado

- `app/services/payment_gateways.py` contém adapters de checkout hospedado para Mercado Pago, PagBank, Asaas, Stripe e Pagar.me. O PDV permite Pix ou cartão de crédito em uma parcela; pagamento presencial em terminal não faz parte desta entrega.
- `app/payments.py` fornece configuração por empresa, criação do checkout, consulta manual do status, listagem de pagamentos pendentes e endpoints de webhook por provedor/empresa.
- O fluxo manual existente (`POST /sales/complete`) permanece separado. No checkout hospedado, a venda, os pagamentos e a baixa do estoque só são efetivados depois de validação server-to-server do estado, valor e referência externa.
- `app/sales.py` desconta as reservas pendentes do estoque disponível também nas vendas manuais. `app/cash.py` impede fechar o caixa enquanto houver cobranças pendentes e informa ao operador que precisa consultá-las.
- `app/db.py` adiciona configurações cifradas por empresa, tentativas de checkout, itens reservados e registro idempotente de eventos. Migrações preservam os bancos existentes; triggers protegem reservas e impedem fechar o caixa com cobrança pendente.
- `PAYMENT_ENCRYPTION_KEY` é uma chave Fernet dedicada, obrigatória para configurar credenciais. Ela deve ser mantida no ambiente do serviço, separada de `FLASK_SECRET_KEY`; sem ela, os gateways não podem ser configurados.
- A exceção à proteção CSRF é restrita ao endpoint de webhook. Mercado Pago, PagBank, Asaas e Stripe validam a assinatura/token próprio. No Pagar.me, o callback funciona apenas como aviso; o sistema consulta a API autenticada e confere estado, valor e referência antes de confirmar a venda.

### Configuração e limites

- O gestor da empresa configura cada provedor em **Gateways**. As credenciais nunca são exibidas novamente após salvar; deixar o campo secreto vazio mantém o valor já armazenado.
- Configure o endpoint `https://<domínio>/payments/webhook/<company_id>/<provider>` no painel de cada conta gateway e selecione os eventos de pagamento relevantes. A configuração automática de webhook no provedor não foi implementada.
- Para testes, configure `environment=sandbox` quando disponível (PagBank, Asaas e Pagar.me) e use credenciais de teste no Mercado Pago/Stripe. Não use credenciais reais até concluir o teste de compra, retorno aprovado/recusado, repetição de webhook e expiração.
- Quando a chamada externa falha depois da criação local, o estado pode exigir consulta/reconciliação. A tela **Pagamentos pendentes** permite consultar novamente o provedor; não há tarefa automática de expiração nem cancelamento remoto nesta etapa.
- O cancelamento de uma venda aprovada não solicita estorno ao gateway. A conciliação/estorno remoto e captura em terminal permanecem fora do escopo desta primeira versão.

### Próximas validações necessárias

1. Gerar e instalar `PAYMENT_ENCRYPTION_KEY` no ambiente do serviço; não registrar a chave no SQLite ou no repositório.
2. Configurar credenciais sandbox de cada provedor e registrar o endpoint de webhook correspondente no painel da conta.
3. Executar cenários reais de sandbox de Pix/crédito: pendente, aprovado, recusado, valor divergente, webhook repetido, timeout, estoque concorrente e fechamento do caixa.
4. Confirmar as exigências de cada conta, país e contrato; métodos habilitados podem variar por provedor.
5. Planejar separadamente parcelamento, taxas/juros, expiração automática, cancelamento/estorno e pagamento em terminal.

**Validação local:** `python -m unittest discover -s tests -v` — 25 testes aprovados, incluindo credenciais cifradas, adapters simulados dos cinco provedores, reserva de estoque, aprovação idempotente por webhook e bloqueio de fechamento do caixa. As APIs externas ainda não foram exercitadas com credenciais sandbox ou de produção.
