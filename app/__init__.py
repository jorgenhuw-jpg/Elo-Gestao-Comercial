"""Aplicação Flask para gestão comercial de pequenas lojas."""
import mimetypes
import os
from datetime import timedelta
from flask import Flask, request
from werkzeug.middleware.proxy_fix import ProxyFix
from .db import init_master, migrate_tenants, register_teardown
from .auth import auth_bp
from .main import main_bp
from .catalog import catalog_bp
from .cash import cash_bp
from .sales import sales_bp
from .orders import orders_bp
from .finance import finance_bp
from .admin import admin_bp
from .support import support_bp
from .payments import payments_bp
from .cliente_api import cliente_api_bp
from .pwa_admin import pwa_admin_bp
from .pwa_site import pwa_site_bp
from .product_images import product_images_bp
from .security import csrf_protect, csrf_token
from .sessions import ServerSideSessionInterface

mimetypes.add_type("text/javascript", ".js")

def create_app(test_config=None):
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    app = Flask(__name__, instance_relative_config=True,
                template_folder=os.path.join(project_root, "templates"),
                static_folder=os.path.join(project_root, "static"))
    os.makedirs(app.instance_path, exist_ok=True)
    trusted_hosts = [host.strip() for host in os.environ.get(
        "TRUSTED_HOSTS", "localhost,127.0.0.1"
    ).split(",") if host.strip()]
    # Cookie Secure é fail-closed: fora de um ambiente restrito a loopback o
    # padrão exige HTTPS, mas COOKIE_SECURE pode forçar o valor.
    local_only = bool(trusted_hosts) and all(
        host.lower() in {"localhost", "127.0.0.1", "::1"} for host in trusted_hosts
    )
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("FLASK_SECRET_KEY"),
        MASTER_DB=os.path.join(app.instance_path, "master.sqlite3"),
        TENANT_DIR=os.path.join(app.instance_path, "companies"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0" if local_only else "1") == "1",
        SESSION_REFRESH_EACH_REQUEST=False,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        # X-Forwarded-* só é confiável atrás de um proxy reverso controlado.
        TRUST_PROXY=os.environ.get("TRUST_PROXY", "0") == "1",
        PAYMENT_ENCRYPTION_KEY=os.environ.get("PAYMENT_ENCRYPTION_KEY", ""),
        PAYMENT_ENCRYPTION_KEYS_OLD=os.environ.get("PAYMENT_ENCRYPTION_KEYS_OLD", ""),
        PAYMENT_ENCRYPTION_KEY_PREVIOUS=os.environ.get("PAYMENT_ENCRYPTION_KEY_PREVIOUS", ""),
        TRUSTED_HOSTS=trusted_hosts,
        CORS_ALLOWED_ORIGIN=os.environ.get("CORS_ALLOWED_ORIGIN", ""),
        GOOGLE_OAUTH_CLIENT_ID=os.environ.get("GOOGLE_OAUTH_CLIENT_ID", ""),
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        MAX_FORM_MEMORY_SIZE=64 * 1024,
        MAX_FORM_PARTS=200,
    )
    if test_config:
        app.config.update(test_config)
    if "PRODUCT_IMAGE_DIR" not in app.config:
        app.config["PRODUCT_IMAGE_DIR"] = os.path.join(
            os.path.dirname(app.config["TENANT_DIR"]), "product-images"
        )
    os.makedirs(app.config["PRODUCT_IMAGE_DIR"], exist_ok=True)
    # O diretório de instância guarda o segredo, os bancos e os hashes de senha.
    if os.name == "posix":
        for directory in (app.instance_path, app.config["TENANT_DIR"], app.config["PRODUCT_IMAGE_DIR"]):
            try:
                os.makedirs(directory, exist_ok=True)
                os.chmod(directory, 0o700)
            except OSError:
                app.logger.warning("Não foi possível restringir as permissões de %s.", directory)
    if not app.config["SECRET_KEY"]:
        secret_file = os.path.join(app.instance_path, "secret.key")
        if os.path.exists(secret_file):
            with open(secret_file, "rb") as f:
                app.config["SECRET_KEY"] = f.read()
        else:
            secret = os.urandom(48)
            try:
                fd = os.open(secret_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(secret)
                app.config["SECRET_KEY"] = secret
            except FileExistsError:
                with open(secret_file, "rb") as f:
                    app.config["SECRET_KEY"] = f.read()
    secret_key = app.config["SECRET_KEY"]
    secret_bytes = secret_key.encode("utf-8") if isinstance(secret_key, str) else secret_key
    if not isinstance(secret_bytes, bytes) or len(secret_bytes) < 32:
        raise RuntimeError("FLASK_SECRET_KEY/instance/secret.key precisa ter pelo menos 32 bytes aleatórios.")
    os.makedirs(app.config["TENANT_DIR"], exist_ok=True)
    init_master(app)
    migrate_tenants(app)
    register_teardown(app)
    # Os dados de sessão vivem no servidor; o cookie carrega apenas um sid opaco.
    app.session_interface = ServerSideSessionInterface()
    for bp in (auth_bp, main_bp, catalog_bp, cash_bp, sales_bp, orders_bp, finance_bp, admin_bp, support_bp, payments_bp, cliente_api_bp, pwa_admin_bp, pwa_site_bp, product_images_bp):
        app.register_blueprint(bp)
    app.before_request(csrf_protect)
    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    def asset_version(filename):
        """Versão do arquivo estático para invalidar cache após cada deploy."""
        try:
            return int(os.path.getmtime(os.path.join(app.static_folder, filename)))
        except OSError:
            return 0

    @app.context_processor
    def inject_helpers():
        from datetime import datetime
        from .services.clients import format_document, format_phone, format_zip
        from .services.money import fmt
        return {
            "csrf_token": csrf_token,
            "fmt": fmt,
            "now": datetime.now(),
            "asset_version": asset_version,
            "format_document": format_document,
            "format_phone": format_phone,
            "format_zip": format_zip,
        }

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # As páginas estáticas do PWA usam scripts/estilos inline próprios e o
        # SDK do Google; por isso recebem uma CSP específica. O restante da
        # aplicação mantém a política estrita (sem 'unsafe-inline').
        is_pwa = bool(request.endpoint and request.endpoint.startswith("pwa_site."))
        if is_pwa:
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://accounts.google.com; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://accounts.google.com; "
                "img-src 'self' data:; font-src 'self' data: https://cdn.jsdelivr.net; "
                "connect-src 'self' https://accounts.google.com; "
                "frame-src https://accounts.google.com; "
                "form-action 'self'; frame-ancestors 'none'; "
                "base-uri 'self'; object-src 'none'"
            )
        else:
            csp = (
                "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net https://accounts.google.com; "
                "style-src 'self' https://cdn.jsdelivr.net; "
                "img-src 'self' data:; font-src 'self' data: https://cdn.jsdelivr.net; "
                "connect-src 'self' https://accounts.google.com; "
                "frame-src https://accounts.google.com; "
                "form-action 'self'; frame-ancestors 'none'; "
                "base-uri 'self'; object-src 'none'"
            )
        # Só sob HTTPS: em HTTP o navegador reescreveria as requisições para https
        # e o acesso por IP/porta deixaria de funcionar.
        if app.config["SESSION_COOKIE_SECURE"]:
            csp += "; upgrade-insecure-requests"
        response.headers["Content-Security-Policy"] = csp
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        response.headers["Cache-Control"] = "no-store"
        if app.config["SESSION_COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"

        # CORS restrito: só permite a origem configurada (ex: domínio do PWA)
        cors_origin = app.config.get("CORS_ALLOWED_ORIGIN")
        if cors_origin:
            response.headers["Access-Control-Allow-Origin"] = cors_origin
            response.headers["Access-Control-Allow-Credentials"] = "true"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-CSRF-Token"
        return response

    @app.cli.command("create-admin")
    def create_admin_command():
        """Cria o usuário administrador inicial com validação interativa."""
        from getpass import getpass
        import click
        import re
        import sqlite3
        from .services.accounts import create_admin

        name = click.prompt("Nome do administrador").strip()
        while not 2 <= len(name) <= 150:
            click.echo("Informe um nome com 2 a 150 caracteres.")
            name = click.prompt("Nome do administrador").strip()

        email = click.prompt("E-mail").strip().lower()
        while len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            click.echo("E-mail inválido. Informe um endereço como nome@exemplo.com.")
            email = click.prompt("E-mail").strip().lower()

        while True:
            password = getpass("Senha (mínimo 12 caracteres): ")
            if not 12 <= len(password) <= 256:
                click.echo("A senha precisa ter entre 12 e 256 caracteres. Tente novamente.")
                continue
            confirmation = getpass("Confirme a senha: ")
            if password != confirmation:
                click.echo("As senhas não coincidem. Tente novamente.")
                continue
            try:
                create_admin(app, name, email, password)
            except sqlite3.IntegrityError:
                click.echo("Este e-mail já está cadastrado.")
                email = click.prompt("Informe outro e-mail").strip().lower()
                while len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                    click.echo("E-mail inválido. Informe um endereço como nome@exemplo.com.")
                    email = click.prompt("E-mail").strip().lower()
                continue
            except ValueError as error:
                click.echo(f"{error} Tente novamente.")
                continue
            click.echo("Administrador criado com sucesso.")
            break

    @app.cli.command("rotate-payment-keys")
    def rotate_payment_keys_command():
        """Recriptografa as credenciais de gateway com a chave primária atual."""
        import click
        from .services.payment_gateways import GatewayError, key_fingerprint, rotate_all_credentials

        try:
            fingerprint = key_fingerprint()
        except GatewayError as error:
            raise click.ClickException(str(error))
        if not fingerprint:
            raise click.ClickException("PAYMENT_ENCRYPTION_KEY não está configurada.")
        click.echo(f"Chave primária: {fingerprint}")
        try:
            report = rotate_all_credentials()
        except GatewayError as error:
            raise click.ClickException(str(error))
        for item in report:
            click.echo(
                f"Empresa {item['company_id']} ({item['company']}): "
                f"{item['rotated']} credencial(is) recriptografada(s)."
            )
            for provider, message in item["failed"]:
                click.echo(f"  FALHA {provider}: {message}", err=True)
        if any(item["failed"] for item in report):
            raise click.ClickException("Algumas credenciais não puderam ser recriptografadas.")

    @app.template_filter("stars")
    def stars_filter(estrelas):
        """Converte um numero de estrelas (1-5) em caracteres ★/☆."""
        try:
            n = max(0, min(5, int(estrelas or 0)))
        except (TypeError, ValueError):
            n = 0
        return "★" * n + "☆" * (5 - n)

    return app
