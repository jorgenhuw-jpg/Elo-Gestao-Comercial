"""Regressões de segurança usando bancos temporários, sem alterar dados da loja."""
import io
import json
import os
import secrets
import shutil
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from app import create_app
from app.db import _connect, init_master, master_db, migrate_tenants
from app.services import totp
from app.services.accounts import (
    add_user, create_admin, create_company, disable_totp, enable_totp, recovery_remaining,
)
from app.services.cep import CepNotFound, CepUnavailable, lookup_cep
from app.services.money import cents
from app.services.payment_gateways import (
    GatewayError, create_checkout, decrypt_credentials, encrypt_credentials, fetch_payment,
    rotate_all_credentials, rotate_credentials,
)
from app.services.sales import reserved_units
from scripts.backup import backup_one

PASSWORD = "Senha-de-teste-123!"


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = SimpleNamespace(name=os.path.join(os.path.dirname(os.path.abspath(__file__)), "test-run-" + secrets.token_hex(8)))
        os.makedirs(self.temp.name)
        self.app = create_app({
            "TESTING": True, "SECRET_KEY": "test-secret-" * 5,
            "MASTER_DB": os.path.join(self.temp.name, "master.sqlite3"),
            "TENANT_DIR": os.path.join(self.temp.name, "companies"),
            "SESSION_COOKIE_SECURE": False,
            "TRUSTED_HOSTS": ["localhost", "127.0.0.1"],
            "GOOGLE_OAUTH_CLIENT_ID": "test-client.apps.googleusercontent.com",
        })
        with self.app.app_context():
            self.company = create_company(self.app, "Loja Teste", "", 8100000)
            self.other_company = create_company(self.app, "Outra Loja", "", 8100000)
            for name, email, role, company in (
                ("Gestor", "gestor@example.com", "LOJA", self.company),
                ("Vendedor", "vendedor@example.com", "VENDEDOR", self.company),
                ("Outro Gestor", "outro@example.com", "LOJA", self.other_company),
            ):
                add_user(name, email, PASSWORD, role, company)
            self.manager_id = master_db().execute("SELECT id FROM users WHERE email='gestor@example.com'").fetchone()[0]
            self.seller_id = master_db().execute("SELECT id FROM users WHERE email='vendedor@example.com'").fetchone()[0]
            for company, product_name in ((self.company, "<script>alert(1)</script>"), (self.other_company, "SEGREDO-OUTRA-LOJA")):
                key = master_db().execute("SELECT db_key FROM companies WHERE id=?", (company,)).fetchone()[0]
                path = os.path.join(self.app.config["TENANT_DIR"], key + ".sqlite3")
                if company == self.company:
                    self.tenant_path = path
                db = _connect(path)
                try:
                    db.execute("INSERT INTO products(id,sku,name,price_cents,stock) VALUES(1,'TESTE',?,1000,10)", (product_name,))
                    db.execute("INSERT INTO cash_sessions(id,opened_by,opening_cents) VALUES(1,?,0)", (self.manager_id,))
                    for sale_id, user_id in ((1, self.seller_id), (2, self.manager_id)):
                        db.execute("INSERT INTO sales(id,receipt_code,cash_id,user_id,subtotal_cents,total_cents) VALUES(?,?,1,?,1000,1000)", (sale_id, f"TEST-{sale_id}", user_id))
                        db.execute("INSERT INTO sale_items(sale_id,product_id,product_name,qty,unit_price_cents,unit_cost_cents,line_total_cents) VALUES(?,1,?,1,1000,0,1000)", (sale_id, product_name))
                        db.execute("INSERT INTO payments(sale_id,method,amount_cents) VALUES(?,'PIX',1000)", (sale_id,))
                    db.commit()
                finally:
                    db.close()
        self.client = self.app.test_client()

    def tearDown(self):
        assert os.path.commonpath([os.path.realpath(self.temp.name), os.path.dirname(os.path.abspath(__file__))]) == os.path.dirname(os.path.abspath(__file__))
        shutil.rmtree(self.temp.name)

    def token(self):
        with self.client.session_transaction() as saved:
            return saved["csrf_token"]

    def login(self, email="gestor@example.com", password=PASSWORD):
        self.client.get("/login")
        return self.client.post("/login", data={"email": email, "password": password, "csrf_token": self.token()})

    def post(self, path, data=None, **kwargs):
        data = dict(data or {})
        data["csrf_token"] = self.token()
        return self.client.post(path, data=data, **kwargs)

    def master_change(self, query, args=()):
        with self.app.app_context():
            master_db().execute(query, args)
            master_db().commit()

    def stock_and_sales(self):
        db = _connect(self.tenant_path)
        try:
            return db.execute("SELECT stock FROM products WHERE id=1").fetchone()[0], db.execute("SELECT COUNT(*) FROM sales").fetchone()[0]
        finally:
            db.close()

    def client_form(self, **overrides):
        data = {
            "person_type": "PF", "name": "Maria Silva", "trade_name": "",
            "document": "529.982.247-25", "phone": "(11) 91234-5678",
            "email": "maria@example.com",
            "zip": "01001-000", "street": "Praça da Sé", "number": "100",
            "complement": "Sala 1", "district": "Sé", "city": "São Paulo",
            "state": "SP", "delivery_same": "1", "notes": "Entregar pela manhã",
            "marketing_consent": "1",
        }
        data.update(overrides)
        return data

    def tenant_row(self, query, args=()):
        db = _connect(self.tenant_path)
        try:
            return db.execute(query, args).fetchone()
        finally:
            db.close()

    def test_csrf_requires_nonempty_token_even_without_previous_cookie(self):
        self.assertEqual(self.client.post("/login", data={"email": "gestor@example.com", "password": PASSWORD}).status_code, 400)
        self.client.get("/login")
        self.assertEqual(self.client.post("/logout").status_code, 400)
        self.assertEqual(self.client.post("/logout", data={"csrf_token": "é"}).status_code, 400)

    def test_foreign_origin_and_untrusted_host_are_rejected(self):
        self.client.get("/login")
        self.assertEqual(self.post("/logout", headers={"Origin": "https://evil.example"}).status_code, 400)
        self.assertEqual(self.post("/logout", headers={"Origin": "http://[invalid"}).status_code, 400)
        self.assertEqual(self.client.get("/login", headers={"Host": "evil.example"}).status_code, 400)

    def test_session_contains_no_database_key_or_password_hash(self):
        self.assertEqual(self.login().status_code, 302)
        with self.client.session_transaction() as saved:
            self.assertEqual(set(saved["company"]), {"id", "name", "annual_limit_cents"})
            self.assertEqual(set(saved["user"]), {"id", "name", "role", "company_id"})
            self.assertTrue(saved.get("auth_token"))

    def test_deactivated_user_loses_existing_session(self):
        self.login()
        self.master_change("UPDATE users SET active=0 WHERE id=?", (self.manager_id,))
        self.assertIn("/login", self.client.get("/sales/").location)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)

    def test_deactivated_company_loses_existing_session(self):
        self.login()
        self.master_change("UPDATE companies SET active=0 WHERE id=?", (self.company,))
        self.assertIn("/login", self.client.get("/sales/").location)

    def test_current_role_is_read_from_server(self):
        self.login()
        self.master_change("UPDATE users SET role='VENDEDOR' WHERE id=?", (self.manager_id,))
        self.assertEqual(self.client.get("/finance/").status_code, 403)

    def test_logout_revokes_copied_cookie(self):
        self.login()
        self.client.get("/sales/")
        stolen = self.client.get_cookie(self.app.config["SESSION_COOKIE_NAME"]).value
        self.post("/logout")
        second = self.app.test_client()
        second.set_cookie(self.app.config["SESSION_COOKIE_NAME"], stolen)
        self.assertIn("/login", second.get("/sales/").location)

    def test_server_expiration_is_enforced(self):
        self.login()
        self.master_change("UPDATE auth_sessions SET expires_at=0")
        self.assertIn("/login", self.client.get("/sales/").location)

    def test_toggle_user_permanently_revokes_previous_cookie(self):
        self.login("vendedor@example.com")
        self.client.get("/sales/")
        stolen = self.client.get_cookie(self.app.config["SESSION_COOKIE_NAME"]).value
        self.client = self.app.test_client()
        self.login()
        self.client.get("/sales/")
        self.post(f"/admin/users/{self.seller_id}/toggle")
        self.post(f"/admin/users/{self.seller_id}/toggle")
        second = self.app.test_client()
        second.set_cookie(self.app.config["SESSION_COOKIE_NAME"], stolen)
        self.assertIn("/login", second.get("/sales/").location)

    def test_authenticated_user_can_change_password_and_revoke_other_sessions(self):
        self.login()
        self.client.get("/sales/")
        other = self.app.test_client()
        other.get("/login")
        with other.session_transaction() as saved:
            other_token = saved["csrf_token"]
        other.post("/login", data={
            "email": "gestor@example.com", "password": PASSWORD,
            "csrf_token": other_token,
        })
        self.assertEqual(other.get("/sales/").status_code, 200)

        page = self.client.get("/seguranca")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Trocar senha", page.get_data(as_text=True))

        wrong = self.post("/seguranca", {
            "action": "change_password", "current_password": "senha-errada",
            "new_password": "NovaSenha-123!", "confirm_password": "NovaSenha-123!",
        })
        self.assertEqual(wrong.status_code, 302)
        self.assertEqual(self.client.get("/sales/").status_code, 200)

        mismatch = self.post("/seguranca", {
            "action": "change_password", "current_password": PASSWORD,
            "new_password": "NovaSenha-123!", "confirm_password": "OutraSenha-123!",
        })
        self.assertEqual(mismatch.status_code, 302)

        changed = self.post("/seguranca", {
            "action": "change_password", "current_password": PASSWORD,
            "new_password": "NovaSenha-123!", "confirm_password": "NovaSenha-123!",
        })
        self.assertEqual(changed.status_code, 302)
        self.assertEqual(self.client.get("/sales/").status_code, 200)
        self.assertIn("/login", other.get("/sales/").location)

        old_login = self.app.test_client()
        old_login.get("/login")
        with old_login.session_transaction() as saved:
            old_token = saved["csrf_token"]
        old_response = old_login.post("/login", data={
            "email": "gestor@example.com", "password": PASSWORD,
            "csrf_token": old_token,
        })
        self.assertIn("E-mail ou senha inválidos", old_response.get_data(as_text=True))

        new_login = self.app.test_client()
        new_login.get("/login")
        with new_login.session_transaction() as saved:
            new_token = saved["csrf_token"]
        new_response = new_login.post("/login", data={
            "email": "gestor@example.com", "password": "NovaSenha-123!",
            "csrf_token": new_token,
        })
        self.assertEqual(new_response.status_code, 302)

    def test_support_rejects_unsafe_external_links(self):
        self.login()
        self.client.get("/sales/")
        for url in ("javascript:alert(1)", "http://example.com", "https://user:pass@example.com", "https://[invalid", "https://example.com\\evil"):
            self.post("/support/save", {"name": "Técnico", "remotely_url": url})
        db = _connect(self.tenant_path)
        try:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM support_contacts").fetchone()[0], 0)
        finally:
            db.close()

    def test_seller_cannot_open_management_or_other_receipts(self):
        self.login("vendedor@example.com")
        for path in ("/dashboard", "/products", "/suppliers", "/cash/", "/finance/", "/admin/users", "/support/", "/sales/history", "/sales/2/receipt"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 403)
        self.assertEqual(self.client.get("/clients").status_code, 200)
        self.assertEqual(self.client.get("/sales/1/receipt").status_code, 200)

    def test_tenant_isolation_survives_stale_company_context(self):
        self.login("outro@example.com")
        with self.client.session_transaction() as saved:
            saved["company"] = {"id": self.company, "name": "Contexto antigo"}
        response = self.client.get("/sales/1/receipt")
        self.assertIn(b"SEGREDO-OUTRA-LOJA", response.data)
        self.assertNotIn(b"alert(1)", response.data)

    def test_login_attempts_are_limited(self):
        for _ in range(8):
            self.assertEqual(self.login(password="senha-errada").status_code, 200)
        self.assertEqual(self.login().status_code, 200)
        self.master_change("UPDATE login_attempts SET blocked_until=0,window_started=0")
        self.assertEqual(self.login().status_code, 302)

    def enable_2fa(self, user_id=None):
        secret = totp.new_secret()
        with self.app.app_context():
            self.recovery_codes = enable_totp(user_id or self.manager_id, secret)
        return secret

    def test_2fa_requires_totp_and_has_no_token_approval_routes(self):
        secret = self.enable_2fa()
        response = self.login()
        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("Verificação de Acesso", page)
        self.assertNotIn("check-status", page)
        self.assertNotIn("setInterval", page)
        self.assertNotIn("Microsoft Authenticator", page)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)
            self.assertEqual(saved.get("pre_auth_user"), "gestor@example.com")
            self.assertNotIn("login_token", saved)

        # O fluxo antigo de aprovação por token foi removido.
        self.assertEqual(self.client.get("/login/check-status/qualquer").status_code, 404)
        self.assertEqual(self.client.get("/login/verify/qualquer").status_code, 404)

        # Código errado não cria sessão.
        response = self.post("/login/2fa", {"otp": "000000"})
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)

        # Código TOTP válido conclui o login.
        response = self.post("/login/2fa", {"otp": totp.code_at(secret)})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as saved:
            self.assertEqual(saved["user"]["id"], self.manager_id)
            self.assertNotIn("pre_auth_user", saved)
            self.assertNotIn("pre_auth_at", saved)

    def test_2fa_pre_auth_expires(self):
        secret = self.enable_2fa()
        self.login()
        with self.client.session_transaction() as saved:
            saved["pre_auth_at"] = 0

        response = self.post("/login/2fa", {"otp": totp.code_at(secret)})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)
            self.assertNotIn("pre_auth_user", saved)

    def test_2fa_stage_cannot_finish_if_totp_was_disabled(self):
        self.enable_2fa()
        self.login()
        with self.app.app_context():
            disable_totp(self.manager_id)

        response = self.post("/login/2fa", {"otp": "000000"})
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)

    def test_authenticate_has_no_otp_bypass_parameter(self):
        from app.services.accounts import authenticate

        with self.app.app_context(), self.assertRaises(TypeError):
            authenticate("gestor@example.com", PASSWORD, bypass_otp=True)

    def test_preview_rejects_malformed_fractional_and_duplicate_excess_items(self):
        self.login()
        self.client.get("/sales/")
        invalid = [None, [], [{"id": True, "qty": 1}], [{"id": 1, "qty": 1.5}], [{"id": 1, "qty": -1}], [{"id": 1, "qty": 6}, {"id": 1, "qty": 6}], [{"id": 1, "qty": 1}] * 101]
        for items in invalid:
            response = self.client.post("/sales/preview", json={"items": items}, headers={"X-CSRF-Token": self.token()})
            self.assertEqual(response.status_code, 400)
        valid = self.client.post("/sales/preview", json={"items": [{"id": 1, "qty": 2}], "discount": "1,00"}, headers={"X-CSRF-Token": self.token()})
        self.assertEqual(valid.json["total_cents"], 1900)

    def test_payment_validation_and_atomic_sale_stock(self):
        self.login()
        self.client.get("/sales/")
        data = {"items": json.dumps([{"id": 1, "qty": 2}]), "discount": "0", "method[]": ["PIX", "DINHEIRO"], "amount[]": ["20"]}
        self.post("/sales/complete", data)
        self.assertEqual(self.stock_and_sales(), (10, 2))
        data.update({"method[]": ["DINHEIRO"], "amount[]": ["25"]})
        response = self.post("/sales/complete", data)
        self.assertIn("/receipt", response.location)
        self.assertEqual(self.stock_and_sales(), (8, 3))

    def test_hosted_payment_waits_for_verified_idempotent_webhook(self):
        self.login()
        self.client.get("/sales/")
        self.app.config["PAYMENT_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
        credentials = {"secret_key": "sk_test_value", "webhook_secret": "whsec_test_value"}
        with self.app.app_context():
            ciphertext = encrypt_credentials(credentials)
            self.assertEqual(decrypt_credentials(ciphertext), credentials)
        self.assertNotIn("sk_test_value", ciphertext)
        tenant = _connect(self.tenant_path)
        try:
            tenant.execute(
                "INSERT INTO payment_provider_configs(provider,credentials_ciphertext,enabled) VALUES('STRIPE',?,1)",
                (ciphertext,),
            )
            tenant.commit()
        finally:
            tenant.close()

        form = {"items": json.dumps([{"id": 1, "qty": 1}]), "discount": "0",
                "provider": "STRIPE", "gateway_method": "PIX"}
        with patch("app.payments.create_checkout", return_value={
            "external_id": "cs_test_checkout", "url": "https://checkout.stripe.com/pay/test", "pix": "",
        }):
            response = self.post("/payments/checkout", form)
        self.assertIn("/payments/checkout/", response.location)
        self.assertEqual(self.stock_and_sales(), (10, 2))
        manual = self.post("/sales/complete", {
            "items": json.dumps([{"id": 1, "qty": 10}]), "discount": "0",
            "method[]": ["DINHEIRO"], "amount[]": ["100"],
        })
        self.assertIn("/sales", manual.location)
        self.assertEqual(self.stock_and_sales(), (10, 2))

        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute("SELECT * FROM payment_checkouts").fetchone()
            self.assertEqual(checkout["status"], "PENDING")
            reference = checkout["external_reference"]
            checkout_id = checkout["id"]
        finally:
            tenant.close()

        event = {"id": "evt_test_payment", "type": "checkout.session.completed",
                 "data": {"object": {"id": "cs_test_checkout"}}}
        with patch("app.payments.verify_webhook", return_value=True), patch(
            "app.payments.fetch_payment", return_value={
                "id": "cs_test_checkout", "status": "paid", "amount_cents": 1000, "reference": reference,
            },
        ):
            first = self.client.post("/payments/webhook/1/stripe", json=event)
            second = self.client.post("/payments/webhook/1/stripe", json=event)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json["duplicate"], True)
        self.assertEqual(self.stock_and_sales(), (9, 3))
        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute("SELECT status,sale_id FROM payment_checkouts WHERE id=?", (checkout_id,)).fetchone()
            self.assertEqual(checkout["status"], "APPROVED")
            self.assertIsNotNone(checkout["sale_id"])
            self.assertEqual(tenant.execute("SELECT COUNT(*) FROM payment_webhook_events").fetchone()[0], 1)
        finally:
            tenant.close()

    def test_cash_cannot_close_while_hosted_checkout_is_pending(self):
        self.login()
        self.client.get("/cash/")
        tenant = _connect(self.tenant_path)
        try:
            tenant.execute(
                "INSERT INTO payment_checkouts(provider,external_reference,status,method,amount_cents,cash_id,"
                "user_id,subtotal_cents) VALUES('STRIPE','pending-close-test','PENDING','PIX',1000,1,?,1000)",
                (self.manager_id,),
            )
            tenant.commit()
        finally:
            tenant.close()
        response = self.post("/cash/close", {"closing": "0"})
        self.assertIn("/cash", response.location)
        tenant = _connect(self.tenant_path)
        try:
            self.assertEqual(tenant.execute("SELECT status FROM cash_sessions WHERE id=1").fetchone()[0], "OPEN")
            tenant.execute("UPDATE payment_checkouts SET status='REJECTED' WHERE external_reference='pending-close-test'")
            tenant.commit()
        finally:
            tenant.close()
        self.post("/cash/close", {"closing": "0"})
        tenant = _connect(self.tenant_path)
        try:
            self.assertEqual(tenant.execute("SELECT status FROM cash_sessions WHERE id=1").fetchone()[0], "CLOSED")
        finally:
            tenant.close()

    def test_totp_recovery_codes_are_single_use(self):
        self.enable_2fa()
        codes = self.recovery_codes
        self.assertEqual(len(codes), 10)
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 10)
        self.assertEqual(self.login().status_code, 200)

        used = self.post("/login/2fa", {"recovery_code": codes[0]})
        self.assertEqual(used.status_code, 302)
        with self.client.session_transaction() as saved:
            self.assertEqual(saved["user"]["id"], self.manager_id)
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 9)

        self.client.get("/sales/")
        self.post("/logout")
        self.login()
        repeated = self.post("/login/2fa", {"recovery_code": codes[0]})
        self.assertEqual(repeated.status_code, 200)
        with self.client.session_transaction() as saved:
            self.assertNotIn("user", saved)
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 9)

        second = self.post("/login/2fa", {"recovery_code": codes[1]})
        self.assertEqual(second.status_code, 302)
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 8)
        page = self.client.get("/seguranca")
        self.assertIn("Códigos disponíveis: <strong>8</strong>", page.get_data(as_text=True))

    def test_enabling_2fa_shows_recovery_codes_and_regeneration(self):
        self.login()
        self.client.get("/seguranca")
        self.assertEqual(self.post("/seguranca", {"action": "start"}).status_code, 302)
        with self.client.session_transaction() as saved:
            secret = saved["totp_pending"]
        confirm = self.post("/seguranca", {"action": "confirm", "code": totp.code_at(secret)})
        self.assertEqual(confirm.status_code, 200)
        page = confirm.get_data(as_text=True)
        self.assertIn("recovery-code", page)
        self.assertNotIn("bg-body-tertiary", page)
        self.assertIn("Códigos de recuperação", page)
        self.assertIn("não serão exibidos novamente", page)
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 10)

        regenerated = self.post("/seguranca", {
            "action": "regenerate_recovery", "code": totp.code_at(secret),
        })
        self.assertEqual(regenerated.status_code, 200)
        self.assertIn("não serão exibidos novamente", regenerated.get_data(as_text=True))
        with self.app.app_context():
            self.assertEqual(recovery_remaining(self.manager_id), 10)

    def test_expired_checkout_releases_stock_and_cash(self):
        self.login()
        self.client.get("/cash/")
        tenant = _connect(self.tenant_path)
        try:
            cursor = tenant.execute(
                "INSERT INTO payment_checkouts(provider,external_reference,status,method,amount_cents,"
                "cash_id,user_id,subtotal_cents,expires_at) "
                "VALUES('STRIPE','expired-checkout','PENDING','PIX',10000,1,?,10000,"
                "datetime('now','-1 minute'))",
                (self.manager_id,),
            )
            tenant.execute(
                "INSERT INTO payment_checkout_items(checkout_id,product_id,product_name,qty,"
                "unit_price_cents,unit_cost_cents,line_total_cents) VALUES(?,1,'Produto',10,1000,0,10000)",
                (cursor.lastrowid,),
            )
            tenant.commit()
            self.assertEqual(reserved_units(tenant, 1), 0)
        finally:
            tenant.close()

        sale = self.post("/sales/complete", {
            "items": json.dumps([{"id": 1, "qty": 10}]), "discount": "0",
            "method[]": ["DINHEIRO"], "amount[]": ["100"],
        })
        self.assertIn("/receipt", sale.location)
        self.assertEqual(self.stock_and_sales(), (0, 3))

        closed = self.post("/cash/close", {"closing": "100"})
        self.assertIn("/cash", closed.location)
        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute(
                "SELECT status FROM payment_checkouts WHERE external_reference='expired-checkout'"
            ).fetchone()
            self.assertEqual(checkout["status"], "EXPIRED")
            self.assertEqual(
                tenant.execute("SELECT status FROM cash_sessions WHERE id=1").fetchone()[0], "CLOSED"
            )
        finally:
            tenant.close()

    def test_late_webhook_approval_needs_manual_reconciliation(self):
        self.client.get("/login")
        self.app.config["PAYMENT_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
        with self.app.app_context():
            ciphertext = encrypt_credentials({"secret_key": "sk_late", "webhook_secret": "whsec_late"})
        tenant = _connect(self.tenant_path)
        try:
            tenant.execute(
                "INSERT INTO payment_provider_configs(provider,credentials_ciphertext,enabled) "
                "VALUES('STRIPE',?,1)", (ciphertext,),
            )
            tenant.execute(
                "INSERT INTO payment_checkouts(provider,external_reference,external_payment_id,status,method,"
                "amount_cents,cash_id,user_id,subtotal_cents,expires_at) "
                "VALUES('STRIPE','late-reference','cs_late','PENDING','PIX',1000,1,?,1000,"
                "datetime('now','-1 minute'))",
                (self.manager_id,),
            )
            tenant.commit()
        finally:
            tenant.close()

        event = {"id": "evt_late", "type": "checkout.session.completed",
                 "data": {"object": {"id": "cs_late"}}}
        with patch("app.payments.verify_webhook", return_value=True), patch(
            "app.payments.fetch_payment", return_value={
                "id": "cs_late", "status": "paid", "amount_cents": 1000,
                "reference": "late-reference",
            },
        ):
            response = self.client.post("/payments/webhook/1/stripe", json=event)
        self.assertEqual(response.status_code, 200)

        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute(
                "SELECT status,sale_id FROM payment_checkouts WHERE external_reference='late-reference'"
            ).fetchone()
            self.assertEqual(checkout["status"], "ERROR")
            self.assertIsNone(checkout["sale_id"])
            self.assertEqual(tenant.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 2)
        finally:
            tenant.close()
        with self.app.app_context():
            audit = master_db().execute(
                "SELECT COUNT(*) FROM audit_log WHERE action='PAYMENT_LATE_APPROVAL'"
            ).fetchone()[0]
        self.assertEqual(audit, 1)

    def test_fernet_key_rotation_reencrypts_with_primary_key(self):
        old_key = Fernet.generate_key().decode("ascii")
        new_key = Fernet.generate_key().decode("ascii")
        self.app.config["PAYMENT_ENCRYPTION_KEY"] = old_key
        with self.app.app_context():
            ciphertext = encrypt_credentials({"secret_key": "sk_old", "webhook_secret": "whsec_old"})

        self.app.config["PAYMENT_ENCRYPTION_KEY"] = new_key
        self.app.config["PAYMENT_ENCRYPTION_KEYS_OLD"] = ""
        with self.app.app_context(), self.assertRaises(GatewayError):
            decrypt_credentials(ciphertext)

        self.app.config["PAYMENT_ENCRYPTION_KEYS_OLD"] = old_key
        with self.app.app_context():
            self.assertEqual(
                decrypt_credentials(ciphertext),
                {"secret_key": "sk_old", "webhook_secret": "whsec_old"},
            )
            rotated, changed = rotate_credentials(ciphertext)
            self.assertTrue(changed)
            self.assertNotEqual(rotated, ciphertext)

        self.app.config["PAYMENT_ENCRYPTION_KEYS_OLD"] = ""
        with self.app.app_context():
            self.assertEqual(
                decrypt_credentials(rotated),
                {"secret_key": "sk_old", "webhook_secret": "whsec_old"},
            )
            self.assertFalse(rotate_credentials(rotated)[1])

    def test_rotate_all_credentials_updates_every_company(self):
        old_key = Fernet.generate_key().decode("ascii")
        new_key = Fernet.generate_key().decode("ascii")
        self.app.config["PAYMENT_ENCRYPTION_KEY"] = old_key
        with self.app.app_context():
            ciphertext = encrypt_credentials({"secret_key": "sk_company", "webhook_secret": "whsec_company"})
        tenant = _connect(self.tenant_path)
        try:
            tenant.execute(
                "INSERT INTO payment_provider_configs(provider,credentials_ciphertext,enabled) "
                "VALUES('STRIPE',?,1)", (ciphertext,),
            )
            tenant.commit()
        finally:
            tenant.close()

        self.app.config["PAYMENT_ENCRYPTION_KEY"] = new_key
        self.app.config["PAYMENT_ENCRYPTION_KEYS_OLD"] = old_key
        with self.app.app_context():
            report = rotate_all_credentials()
            self.assertTrue(any(item["company_id"] == self.company and item["rotated"] == 1 for item in report))
            self.assertFalse(any(item["failed"] for item in report))

        self.app.config["PAYMENT_ENCRYPTION_KEYS_OLD"] = ""
        tenant = _connect(self.tenant_path)
        try:
            stored = tenant.execute(
                "SELECT credentials_ciphertext FROM payment_provider_configs WHERE provider='STRIPE'"
            ).fetchone()[0]
        finally:
            tenant.close()
        with self.app.app_context():
            self.assertEqual(
                decrypt_credentials(stored),
                {"secret_key": "sk_company", "webhook_secret": "whsec_company"},
            )

    def test_payment_management_pages_are_company_scoped(self):
        self.login()
        settings = self.client.get("/payments/settings")
        pending = self.client.get("/payments/pending")
        self.assertEqual(settings.status_code, 200)
        self.assertIn(b"Gateways de pagamento", settings.data)
        self.assertEqual(pending.status_code, 200)
        self.assertIn(b"Nenhum pagamento pendente", pending.data)
        other = self.app.test_client()
        other.get("/login")
        other.post("/login", data={"email": "outro@example.com", "password": PASSWORD,
                                   "csrf_token": self.token_for(other)})
        self.assertEqual(other.get("/payments/pending").status_code, 200)

    def token_for(self, client):
        with client.session_transaction() as saved:
            return saved["csrf_token"]

    def test_provider_adapters_build_hosted_checkout_for_selected_method(self):
        outputs = {
            "MERCADO_PAGO": {"id": "pref", "init_point": "https://www.mercadopago.com/checkout/pref"},
            "PAGBANK": {"id": "CHEC_1", "links": [{"rel": "PAY", "href": "https://checkout.pagseguro.com/pay/1"}]},
            "ASAAS": {"id": "pay_1", "invoiceUrl": "https://www.asaas.com/i/pay_1"},
            "PAGARME": {"id": "pl_1", "url": "https://checkout.pagar.me/pl_1"},
        }
        credentials = {
            "MERCADO_PAGO": {"access_token": "mp"},
            "PAGBANK": {"access_token": "pb", "environment": "sandbox"},
            "ASAAS": {"api_key": "asaas", "environment": "sandbox"},
            "PAGARME": {"secret_key": "pagarme", "environment": "sandbox"},
        }
        for provider in ("MERCADO_PAGO", "PAGBANK", "ASAAS", "PAGARME"):
            side_effect = ([{"id": "cus_1"}, outputs[provider]] if provider == "ASAAS"
                           else [outputs[provider]])
            with self.subTest(provider=provider), self.app.app_context(), patch(
                "app.services.payment_gateways._request_json", side_effect=side_effect
            ) as api:
                result = create_checkout(provider, credentials[provider], "reference", 1000, "PIX",
                                         "Produto teste", "https://pliftsys.muancient.net/webhook",
                                         "https://pliftsys.muancient.net/return")
                self.assertTrue(result["url"].startswith("https://"))
                if provider in {"MERCADO_PAGO", "PAGBANK"}:
                    payload = api.call_args.kwargs["payload"]
                    self.assertEqual(payload["reference_id" if provider == "PAGBANK" else "external_reference"],
                                     "reference")
                elif provider == "PAGARME":
                    payload = api.call_args.kwargs["payload"]
                    self.assertEqual(payload["max_paid_sessions"], 1)
                    self.assertEqual(payload["cart_settings"]["items"][0]["description"], "reference:reference")
                else:
                    self.assertEqual(api.call_args_list[1].kwargs["payload"]["billingType"], "PIX")

        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"id": "cs_test", "url": "https://checkout.stripe.com/pay/test"}
        ).encode()
        with self.app.app_context(), patch("app.services.payment_gateways.urlopen", return_value=response):
            result = create_checkout("STRIPE", {"secret_key": "sk_test"}, "reference", 1000,
                                     "PIX", "Produto teste", "https://pliftsys.muancient.net/webhook",
                                     "https://pliftsys.muancient.net/return")
        self.assertTrue(result["url"].startswith("https://checkout.stripe.com/"))
        with self.app.app_context(), patch("app.services.payment_gateways._request_json", return_value={
            "id": "or_1", "charges": [{"id": "ch_1", "status": "paid", "amount": {"paid": 1000}}],
            "items": [{"description": "reference:order-reference"}],
        }):
            remote = fetch_payment("PAGARME", {"secret_key": "pagarme", "environment": "sandbox"}, "or_1")
        self.assertEqual(remote["reference"], "order-reference")

    def test_inactive_product_can_be_reactivated_from_catalog(self):
        self.login()
        db = _connect(self.tenant_path)
        try:
            db.execute("UPDATE products SET name='Produto reativado',active=0 WHERE id=1")
            db.commit()
        finally:
            db.close()

        response = self.client.get("/products")
        self.assertIn(b"Produtos inativos", response.data)
        self.assertIn(b"Produto reativado", response.data)
        self.assertIn(b"Reativar", response.data)

        response = self.post("/products/1/activate")
        self.assertIn("/products", response.location)
        db = _connect(self.tenant_path)
        try:
            product = db.execute("SELECT active,stock FROM products WHERE id=1").fetchone()
            self.assertEqual(tuple(product), (1, 10))
        finally:
            db.close()

        pos = self.client.get("/sales/")
        self.assertEqual(pos.status_code, 200)
        self.assertIn(b"Produto reativado", pos.data)

    def test_seller_creates_edits_and_searches_clients_but_cannot_deactivate_or_manage_suppliers(self):
        self.login("vendedor@example.com")
        page = self.client.get("/clients")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Novo cliente", page.get_data(as_text=True))

        response = self.post("/clients/save", self.client_form())
        self.assertEqual(response.status_code, 302)
        client = self.tenant_row("SELECT * FROM clients WHERE name='Maria Silva'")
        self.assertIsNotNone(client)
        client_id = client["id"]
        self.assertEqual(client["person_type"], "PF")
        self.assertEqual(client["document"], "52998224725")
        self.assertEqual(client["zip"], "01001-000")
        self.assertEqual(client["delivery_same"], 1)
        self.assertEqual(client["delivery_city"], "")
        self.assertEqual(client["marketing_consent"], 1)

        response = self.post("/clients/save", self.client_form(
            id=str(client_id), city="Campinas", number="200",
        ))
        self.assertEqual(response.status_code, 302)
        edited = self.tenant_row("SELECT city,number FROM clients WHERE id=?", (client_id,))
        self.assertEqual(tuple(edited), ("Campinas", "200"))

        edit_page = self.client.get("/clients", query_string={"edit": client_id})
        self.assertEqual(edit_page.status_code, 200)
        edit_body = edit_page.get_data(as_text=True)
        self.assertIn("529.982.247-25", edit_body)
        self.assertIn("Campinas", edit_body)
        self.assertIn("Mesmo endereço do cliente", edit_body)

        for term in ("Maria", "529.982", "(11) 91234", "Campinas", "01001"):
            with self.subTest(term=term):
                search = self.client.get("/clients", query_string={"q": term})
                self.assertEqual(search.status_code, 200)
                self.assertIn("Maria Silva", search.get_data(as_text=True))
        escaped = self.client.get("/clients", query_string={"q": "%"})
        self.assertNotIn("Maria Silva", escaped.get_data(as_text=True))

        seller_deactivate = self.post(f"/clients/{client_id}/deactivate")
        self.assertEqual(seller_deactivate.status_code, 403)
        self.assertEqual(self.tenant_row("SELECT active FROM clients WHERE id=?", (client_id,))[0], 1)

        supplier = self.post("/suppliers/save", {
            "name": "Fornecedor Proibido", "document": "", "phone": "", "email": "",
        })
        self.assertEqual(supplier.status_code, 403)
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM suppliers")[0], 0)

        pos = self.client.get("/sales/")
        self.assertIn("Maria Silva", pos.get_data(as_text=True))

    def test_client_pj_delivery_validation_and_manager_lifecycle(self):
        self.login()
        self.client.get("/clients")
        invalid_cpf = self.post("/clients/save", self.client_form(document="111.111.111-11"))
        self.assertEqual(invalid_cpf.status_code, 200)
        self.assertIn("Informe um CPF válido.", invalid_cpf.get_data(as_text=True))
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM clients")[0], 0)

        missing_delivery = self.post("/clients/save", self.client_form(
            person_type="PJ", name="Nexo Comércio LTDA",
            document="11.222.333/0001-81", delivery_same="",
        ))
        self.assertEqual(missing_delivery.status_code, 200)
        self.assertIn("Informe o CEP de entrega.", missing_delivery.get_data(as_text=True))

        invalid_state = self.post("/clients/save", self.client_form(state="XX"))
        self.assertEqual(invalid_state.status_code, 200)
        self.assertIn("UF inválida.", invalid_state.get_data(as_text=True))

        pj = self.post("/clients/save", self.client_form(
            person_type="PJ", name="Nexo Comércio LTDA", trade_name="Nexo",
            document="11.222.333/0001-81", delivery_same="",
            delivery_zip="20040-020", delivery_street="Rua da Assembleia",
            delivery_number="10", delivery_district="Centro",
            delivery_city="Rio de Janeiro", delivery_state="RJ",
        ))
        self.assertEqual(pj.status_code, 302)
        client = self.tenant_row("SELECT * FROM clients WHERE name='Nexo Comércio LTDA'")
        self.assertIsNotNone(client)
        client_id = client["id"]
        self.assertEqual(client["person_type"], "PJ")
        self.assertEqual(client["trade_name"], "Nexo")
        self.assertEqual(client["document"], "11222333000181")
        self.assertEqual(client["delivery_same"], 0)
        self.assertEqual(client["delivery_city"], "Rio de Janeiro")
        self.assertEqual(client["delivery_state"], "RJ")

        duplicate = self.post("/clients/save", self.client_form(
            person_type="PJ", name="Nexo Filial", document="11.222.333/0001-81",
        ))
        self.assertEqual(duplicate.status_code, 200)
        self.assertIn("Já existe um cliente", duplicate.get_data(as_text=True))
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM clients")[0], 1)

        listing = self.client.get("/clients")
        self.assertIn("Nexo Comércio LTDA", listing.get_data(as_text=True))
        self.assertIn("Rio de Janeiro/RJ", listing.get_data(as_text=True))

        edit_page = self.client.get("/clients", query_string={"edit": client_id})
        self.assertEqual(edit_page.status_code, 200)
        edit_body = edit_page.get_data(as_text=True)
        self.assertIn("Rua da Assembleia", edit_body)
        self.assertIn('<div id="deliveryFields" class="row g-3 mt-1"', edit_body)

        self.assertEqual(self.post(f"/clients/{client_id}/deactivate").status_code, 302)
        self.assertEqual(self.tenant_row("SELECT active FROM clients WHERE id=?", (client_id,))[0], 0)
        inactive = self.client.get("/clients")
        self.assertIn("Clientes inativos", inactive.get_data(as_text=True))
        self.assertIn("Nexo Comércio LTDA", inactive.get_data(as_text=True))
        self.assertEqual(self.post(f"/clients/{client_id}/activate").status_code, 302)
        self.assertEqual(self.tenant_row("SELECT active FROM clients WHERE id=?", (client_id,))[0], 1)

    def test_cep_endpoint_and_fallback_never_return_number_or_complement(self):
        self.login("vendedor@example.com")
        address = {
            "zip": "01001-000", "street": "Praça da Sé", "district": "Sé",
            "city": "São Paulo", "state": "SP",
        }
        with patch("app.catalog.lookup_cep", return_value=address):
            response = self.client.get("/clients/cep/01001-000")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        self.assertEqual(response.json["street"], "Praça da Sé")
        self.assertNotIn("number", response.json)
        self.assertNotIn("complement", response.json)
        self.assertEqual(self.client.get("/clients/cep/123").status_code, 400)
        with patch("app.catalog.lookup_cep", side_effect=CepNotFound("CEP não encontrado.")):
            self.assertEqual(self.client.get("/clients/cep/99999-999").status_code, 404)
        with patch("app.catalog.lookup_cep", side_effect=CepUnavailable("Serviço indisponível.")):
            self.assertEqual(self.client.get("/clients/cep/01001-000").status_code, 502)

        with patch("app.services.cep._request_json", side_effect=[
            {"erro": True},
            {"cep": "01001000", "street": "Praça da Sé", "neighborhood": "Sé",
             "city": "São Paulo", "state": "SP"},
        ]) as request:
            fallback = lookup_cep("01001-000")
        self.assertEqual(fallback["district"], "Sé")
        self.assertEqual(request.call_count, 2)

        with patch("app.services.cep._request_json", side_effect=[
            OSError("offline"),
            {"cep": "01001000", "street": "Praça da Sé", "neighborhood": "Sé",
             "city": "São Paulo", "state": "SP"},
        ]):
            self.assertEqual(lookup_cep("01001000")["city"], "São Paulo")

        with patch("app.services.cep._request_json", side_effect=OSError("offline")):
            with self.assertRaises(CepUnavailable):
                lookup_cep("01001000")

        # O salvamento manual não depende da consulta de CEP.
        with patch("app.services.cep._request_json", side_effect=OSError("offline")):
            response = self.post("/clients/save", self.client_form(
                zip="99999-999", street="Estrada Sem Serviço", number="S/N",
                district="Zona Rural", city="Cidade Manual", state="GO",
            ))
        self.assertEqual(response.status_code, 302)
        saved = self.tenant_row(
            "SELECT zip,street,city,state FROM clients WHERE name='Maria Silva'"
        )
        self.assertEqual(
            tuple(saved), ("99999-999", "Estrada Sem Serviço", "Cidade Manual", "GO")
        )

    def test_client_fields_migration_backs_up_tenant_and_preserves_clients(self):
        db_key = "loja_legada_clientes"
        with self.app.app_context():
            master_db().execute(
                "INSERT INTO companies(name,db_key) VALUES('Loja Legada','loja_legada_clientes')"
            )
            master_db().commit()
        path = os.path.join(self.app.config["TENANT_DIR"], db_key + ".sqlite3")
        legacy = sqlite3.connect(path)
        try:
            legacy.executescript("""
                CREATE TABLE clients (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                    document TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
                    email TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            legacy.execute("INSERT INTO clients(name,document) VALUES('Cliente Antigo','123')")
            legacy.commit()
        finally:
            legacy.close()

        migrate_tenants(self.app)

        db = _connect(path)
        try:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(clients)")}
            for column in (
                "person_type", "trade_name", "zip", "street", "number", "complement",
                "district", "city", "state", "delivery_same", "delivery_zip",
                "delivery_street", "delivery_number", "delivery_complement",
                "delivery_district", "delivery_city", "delivery_state", "notes",
                "marketing_consent", "updated_at",
            ):
                self.assertIn(column, columns)
            client = db.execute(
                "SELECT * FROM clients WHERE name='Cliente Antigo'"
            ).fetchone()
            self.assertEqual(client["person_type"], "PF")
            self.assertEqual(client["delivery_same"], 1)
            event = db.execute(
                "SELECT detail FROM system_events WHERE event='CLIENT_FIELDS_MIGRATION'"
            ).fetchone()
            self.assertIn("pre-client-fields", event["detail"])
        finally:
            db.close()

        backup_dir = os.path.join(self.app.config["TENANT_DIR"], "backups")
        backups = [
            name for name in os.listdir(backup_dir)
            if name.startswith(db_key + "-") and name.endswith("-pre-client-fields.sqlite3")
        ]
        self.assertEqual(len(backups), 1)

        migrate_tenants(self.app)
        backups = [
            name for name in os.listdir(backup_dir)
            if name.startswith(db_key + "-") and name.endswith("-pre-client-fields.sqlite3")
        ]
        self.assertEqual(len(backups), 1)

    def test_receipt_uses_external_print_script_and_escapes_product_text(self):
        self.login()
        response = self.client.get("/sales/1/receipt")
        self.assertIn(b'id="printReceipt"', response.data)
        self.assertIn(b"/static/receipt.js", response.data)
        self.assertNotIn(b"onclick=", response.data)
        self.assertIn(b"&lt;script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertIn("object-src 'none'", response.headers["Content-Security-Policy"])
        self.assertIn(b"integrity=", response.data)

    def test_order_is_printed_before_payment_and_converted_only_once(self):
        self.login()
        self.client.get("/sales/")
        stock_before, sales_before = self.stock_and_sales()
        created = self.client.post(
            "/orders/new",
            json={"items": [{"id": 1, "qty": 2}], "discount": "1,50",
                  "client_id": "", "notes": "Separar e entregar"},
            headers={"X-CSRF-Token": self.token()},
        )
        self.assertEqual(created.status_code, 200)
        payload = created.get_json()
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["redirect"].endswith("?print=1"))
        self.assertEqual(self.stock_and_sales(), (stock_before, sales_before))
        order = self.tenant_row("SELECT * FROM orders WHERE id=?", (payload["id"],))
        self.assertEqual(order["status"], "OPEN")
        self.assertEqual(order["total_cents"], 1850)
        self.assertEqual(order["notes"], "Separar e entregar")

        printed = self.client.get(payload["redirect"])
        body = printed.get_data(as_text=True)
        self.assertIn(payload["code"], body)
        self.assertIn("PEDIDO", body)
        self.assertIn("Separar e entregar", body)
        self.assertIn("/static/receipt.js", body)
        self.assertIn("Aguardando pagamento", body)
        listing = self.client.get("/orders/")
        self.assertIn(payload["code"], listing.get_data(as_text=True))

        pos = self.client.get("/sales/", query_string={"order": payload["id"]})
        self.assertEqual(pos.status_code, 200)
        pos_body = pos.get_data(as_text=True)
        self.assertIn(payload["code"], pos_body)
        self.assertIn("Reimprimir pedido", pos_body)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", pos_body)
        self.assertIn(f'name="order_id" id="order_id" value="{payload["id"]}"', pos_body)

        data = {"items": json.dumps([{"id": 1, "qty": 2}]), "discount": "1,50",
                "client_id": "", "order_id": str(payload["id"]),
                "method[]": ["PIX"], "amount[]": ["18,50"]}
        converted = self.post("/sales/complete", data)
        self.assertEqual(converted.status_code, 302)
        self.assertIn("/receipt", converted.headers["Location"])
        self.assertEqual(self.stock_and_sales(), (stock_before - 2, sales_before + 1))
        converted_order = self.tenant_row(
            "SELECT status,sale_id FROM orders WHERE id=?", (payload["id"],)
        )
        self.assertEqual(converted_order["status"], "CONVERTED")
        self.assertIsNotNone(converted_order["sale_id"])

        receipt = self.client.get(converted.headers["Location"])
        receipt_body = receipt.get_data(as_text=True)
        self.assertIn(payload["code"], receipt_body)
        self.assertIn("Gestor", receipt_body)

        again = self.post("/sales/complete", data, follow_redirects=True)
        self.assertEqual(again.status_code, 200)
        self.assertIn("não está mais aberto", again.get_data(as_text=True))
        self.assertEqual(self.stock_and_sales(), (stock_before - 2, sales_before + 1))
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM orders")[0], 1)

    def test_order_permissions_cancel_and_pending_checkout_block(self):
        self.login("vendedor@example.com")
        self.client.get("/sales/")
        created = self.client.post(
            "/orders/new",
            json={"items": [{"id": 1, "qty": 1}]},
            headers={"X-CSRF-Token": self.token()},
        )
        order_id = created.get_json()["id"]
        code = created.get_json()["code"]
        self.assertEqual(self.client.get(f"/orders/{order_id}").status_code, 200)
        self.assertEqual(
            self.post(f"/orders/{order_id}/cancel", {"note": "Teste"}).status_code, 403
        )

        with self.app.app_context():
            add_user("Outro Vendedor", "vendedor2@example.com", PASSWORD, "VENDEDOR", self.company)
        self.client.get("/logout")
        self.login("vendedor2@example.com")
        self.assertEqual(self.client.get(f"/orders/{order_id}").status_code, 403)
        self.assertNotIn(
            code, self.client.get("/orders/").get_data(as_text=True)
        )

        self.client.get("/logout")
        self.login()
        self.assertEqual(self.client.get(f"/orders/{order_id}").status_code, 200)
        cancelled = self.post(
            f"/orders/{order_id}/cancel", {"note": "Cliente desistiu"}
        )
        self.assertEqual(cancelled.status_code, 302)
        row = self.tenant_row(
            "SELECT status,cancel_note FROM orders WHERE id=?", (order_id,)
        )
        self.assertEqual(row["status"], "CANCELLED")
        self.assertEqual(row["cancel_note"], "Cliente desistiu")
        blocked = self.post("/sales/complete", {
            "items": json.dumps([{"id": 1, "qty": 1}]), "discount": "0",
            "order_id": str(order_id), "method[]": ["PIX"], "amount[]": ["10"],
        }, follow_redirects=True)
        self.assertIn("não está mais aberto", blocked.get_data(as_text=True))
        self.assertEqual(self.stock_and_sales(), (10, 2))

        pending = self.client.post(
            "/orders/new",
            json={"items": [{"id": 1, "qty": 1}]},
            headers={"X-CSRF-Token": self.token()},
        ).get_json()
        db = _connect(self.tenant_path)
        try:
            db.execute(
                "INSERT INTO payment_checkouts(provider,external_reference,status,method,"
                "amount_cents,cash_id,user_id,subtotal_cents,discount_cents,order_id) "
                "VALUES('PAGBANK','ref-pedido-pendente','PENDING','PIX',1000,1,?,1000,0,?)",
                (self.manager_id, pending["id"]),
            )
            db.commit()
        finally:
            db.close()
        stay = self.post(
            f"/orders/{pending['id']}/cancel", {"note": "Tentativa"},
            follow_redirects=True,
        )
        self.assertIn("pagamento online pendente", stay.get_data(as_text=True))
        self.assertEqual(
            self.tenant_row("SELECT status FROM orders WHERE id=?", (pending["id"],))[0],
            "OPEN",
        )
        conversion = self.post("/sales/complete", {
            "items": json.dumps([{"id": 1, "qty": 1}]), "discount": "0",
            "order_id": str(pending["id"]), "method[]": ["PIX"], "amount[]": ["10"],
        }, follow_redirects=True)
        self.assertIn("pagamento online pendente", conversion.get_data(as_text=True))
        self.assertEqual(self.stock_and_sales(), (10, 2))

    def test_order_checkout_online_converts_only_after_approved_webhook(self):
        self.login()
        self.client.get("/sales/")
        self.app.config["PAYMENT_ENCRYPTION_KEY"] = Fernet.generate_key().decode("ascii")
        with self.app.app_context():
            ciphertext = encrypt_credentials(
                {"secret_key": "sk_order_value", "webhook_secret": "whsec_order_value"}
            )
        tenant = _connect(self.tenant_path)
        try:
            tenant.execute(
                "INSERT INTO payment_provider_configs(provider,credentials_ciphertext,enabled) "
                "VALUES('STRIPE',?,1)",
                (ciphertext,),
            )
            tenant.commit()
        finally:
            tenant.close()

        created = self.client.post(
            "/orders/new",
            json={"items": [{"id": 1, "qty": 2}], "discount": "1,50"},
            headers={"X-CSRF-Token": self.token()},
        ).get_json()
        form = {"items": json.dumps([{"id": 1, "qty": 2}]), "discount": "1,50",
                "client_id": "", "order_id": str(created["id"]),
                "provider": "STRIPE", "gateway_method": "PIX"}

        tampered = self.post("/payments/checkout", {
            **form, "items": json.dumps([{"id": 1, "qty": 3}]),
        })
        self.assertEqual(tampered.status_code, 302)
        tenant = _connect(self.tenant_path)
        try:
            self.assertEqual(
                tenant.execute("SELECT COUNT(*) FROM payment_checkouts").fetchone()[0], 0
            )
        finally:
            tenant.close()

        with patch("app.payments.create_checkout", return_value={
            "external_id": "cs_order_checkout",
            "url": "https://checkout.stripe.com/pay/order", "pix": "",
        }):
            response = self.post("/payments/checkout", form)
        self.assertIn("/payments/checkout/", response.location)
        self.assertEqual(self.stock_and_sales(), (10, 2))
        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute("SELECT * FROM payment_checkouts").fetchone()
            self.assertEqual(checkout["order_id"], created["id"])
            self.assertEqual(checkout["amount_cents"], 1850)
            reference = checkout["external_reference"]
            checkout_id = checkout["id"]
        finally:
            tenant.close()
        self.assertEqual(
            self.tenant_row("SELECT status FROM orders WHERE id=?", (created["id"],))[0], "OPEN"
        )

        event = {"id": "evt_order_payment", "type": "checkout.session.completed",
                 "data": {"object": {"id": "cs_order_checkout"}}}
        with patch("app.payments.verify_webhook", return_value=True), patch(
            "app.payments.fetch_payment", return_value={
                "id": "cs_order_checkout", "status": "paid",
                "amount_cents": 1850, "reference": reference,
            },
        ):
            first = self.client.post("/payments/webhook/1/stripe", json=event)
            second = self.client.post("/payments/webhook/1/stripe", json=event)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.json["duplicate"], True)
        self.assertEqual(self.stock_and_sales(), (8, 3))

        order = self.tenant_row(
            "SELECT status,sale_id FROM orders WHERE id=?", (created["id"],)
        )
        self.assertEqual(order["status"], "CONVERTED")
        self.assertIsNotNone(order["sale_id"])
        tenant = _connect(self.tenant_path)
        try:
            checkout = tenant.execute(
                "SELECT status,sale_id FROM payment_checkouts WHERE id=?", (checkout_id,)
            ).fetchone()
            self.assertEqual(checkout["status"], "APPROVED")
            self.assertEqual(checkout["sale_id"], order["sale_id"])
        finally:
            tenant.close()
        receipt = self.client.get(f"/sales/{order['sale_id']}/receipt")
        self.assertIn(created["code"], receipt.get_data(as_text=True))

    def test_store_details_and_complete_sale_receipt(self):
        self.login()
        page = self.client.get(f"/admin/companies/{self.company}/details")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Dados da loja", page.get_data(as_text=True))

        invalid = self.post(
            f"/admin/companies/{self.company}/details",
            {"document": "111.111.111-11", "street": "Rua Preservada",
             "city": "Campinas"},
        )
        self.assertEqual(invalid.status_code, 200)
        invalid_body = invalid.get_data(as_text=True)
        self.assertIn("CPF ou CNPJ válido", invalid_body)
        self.assertIn("Rua Preservada", invalid_body)
        self.assertIn("Campinas", invalid_body)

        saved = self.post(f"/admin/companies/{self.company}/details", {
            "document": "11.222.333/0001-81", "phone": "(11) 3333-4444",
            "zip": "01001-000", "street": "Praça da Sé", "number": "100",
            "complement": "Sala 1", "district": "Sé", "city": "São Paulo",
            "state": "sp",
        })
        self.assertEqual(saved.status_code, 302)
        with self.app.app_context():
            company = master_db().execute(
                "SELECT * FROM companies WHERE id=?", (self.company,)
            ).fetchone()
        self.assertEqual(company["document"], "11222333000181")
        self.assertEqual(company["zip"], "01001-000")
        self.assertEqual(company["state"], "SP")

        self.post("/clients/save", self.client_form())
        client = self.tenant_row("SELECT id FROM clients WHERE name='Maria Silva'")
        db = _connect(self.tenant_path)
        try:
            db.execute("UPDATE sales SET client_id=? WHERE id=1", (client["id"],))
            db.commit()
        finally:
            db.close()

        receipt = self.client.get("/sales/1/receipt")
        body = receipt.get_data(as_text=True)
        for expected in (
            "Loja Teste", "CNPJ", "11.222.333/0001-81", "Telefone (11) 3333-4444",
            "Praça da Sé, 100 - Sala 1", "Sé - São Paulo/SP", "CEP 01001-000",
            "Gestor", "Maria Silva", "529.982.247-25", "Endereço de entrega",
            "Mesmo endereço do cliente",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, body)

        self.client.get("/logout")
        self.login("outro@example.com")
        self.assertEqual(
            self.client.get(f"/admin/companies/{self.company}/details").status_code, 403
        )
        self.assertEqual(self.post(
            f"/admin/companies/{self.company}/details", {"document": ""}
        ).status_code, 403)

    def test_document_mask_is_present_and_documents_are_stored_as_digits(self):
        self.login()
        details = self.client.get(f"/admin/companies/{self.company}/details")
        self.assertEqual(details.status_code, 200)
        details_body = details.get_data(as_text=True)
        self.assertIn('data-mask="document"', details_body)
        self.assertIn("/static/masks.js", details_body)

        suppliers = self.client.get("/suppliers")
        self.assertEqual(suppliers.status_code, 200)
        self.assertIn('data-mask="document"', suppliers.get_data(as_text=True))

        for label, document, expected in (
            ("Fornecedor CNPJ", "12.345.678/0001-95", "12345678000195"),
            ("Fornecedor CPF", "529.982.247-25", "52998224725"),
            ("Fornecedor livre", "ISENTO", "ISENTO"),
        ):
            with self.subTest(label=label):
                response = self.post("/suppliers/save", {
                    "name": label, "document": document, "phone": "", "email": "",
                })
                self.assertEqual(response.status_code, 302)
                stored = self.tenant_row("SELECT document FROM suppliers WHERE name=?", (label,))
                self.assertEqual(stored["document"], expected)

        listing = self.client.get("/suppliers").get_data(as_text=True)
        self.assertIn("12.345.678/0001-95", listing)
        self.assertIn("529.982.247-25", listing)

        with self.app.app_context():
            company_id = create_company(self.app, "Loja com Documento", "98.765.432/0001-10", 8100000)
            stored = master_db().execute(
                "SELECT document FROM companies WHERE id=?", (company_id,)
            ).fetchone()[0]
        self.assertEqual(stored, "98765432000110")

    def test_orders_migration_backs_up_and_preserves_data(self):
        db_key = "loja_legada_pedidos"
        with self.app.app_context():
            master_db().execute(
                "INSERT INTO companies(name,db_key) VALUES('Loja Pedidos','loja_legada_pedidos')"
            )
            master_db().commit()
        path = os.path.join(self.app.config["TENANT_DIR"], db_key + ".sqlite3")
        legacy = sqlite3.connect(path)
        try:
            legacy.executescript("""
                CREATE TABLE products (
                    id INTEGER PRIMARY KEY, sku TEXT UNIQUE, name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    cost_cents INTEGER NOT NULL DEFAULT 0,
                    price_cents INTEGER NOT NULL, stock INTEGER NOT NULL DEFAULT 0,
                    min_stock INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE payment_checkouts (
                    id INTEGER PRIMARY KEY, provider TEXT NOT NULL,
                    external_reference TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
                    method TEXT NOT NULL, amount_cents INTEGER NOT NULL,
                    cash_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                    subtotal_cents INTEGER NOT NULL,
                    discount_cents INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO products(name,price_cents,stock) VALUES('Produto Legado',500,3);
            """)
            legacy.commit()
        finally:
            legacy.close()

        migrate_tenants(self.app)
        db = _connect(path)
        try:
            tables = {
                item["name"] for item in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertIn("orders", tables)
            self.assertIn("order_items", tables)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM products").fetchone()[0], 1)
            checkout_columns = {
                item["name"] for item in db.execute("PRAGMA table_info(payment_checkouts)")
            }
            self.assertIn("order_id", checkout_columns)
            event = db.execute(
                "SELECT detail FROM system_events WHERE event='ORDERS_MIGRATION'"
            ).fetchone()
            self.assertIn("-pre-orders.sqlite3", event["detail"])
        finally:
            db.close()

        backup_dir = os.path.join(self.app.config["TENANT_DIR"], "backups")
        backups = [
            name for name in os.listdir(backup_dir)
            if name.startswith(db_key + "-") and name.endswith("-pre-orders.sqlite3")
        ]
        self.assertEqual(len(backups), 1)
        migrate_tenants(self.app)
        backups = [
            name for name in os.listdir(backup_dir)
            if name.startswith(db_key + "-") and name.endswith("-pre-orders.sqlite3")
        ]
        self.assertEqual(len(backups), 1)

    def test_money_rejects_nonfinite_and_oversized_values(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e9999", "-1", "9" * 100):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cents(value)
        self.assertEqual(cents("12,34"), 1234)

    def test_request_size_and_security_headers(self):
        self.client.get("/login")
        response = self.client.post("/login", data=b"x" * (2 * 1024 * 1024 + 1), content_type="application/x-www-form-urlencoded")
        self.assertEqual(response.status_code, 413)
        response = self.client.get("/login")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.app.config["SESSION_COOKIE_SECURE"] = True
        self.assertIn("max-age=", self.client.get("/login").headers["Strict-Transport-Security"])

    def test_javascript_assets_have_executable_mime_type(self):
        for path in ("/static/pos.js", "/static/receipt.js", "/static/app-dynamic.js", "/static/clients.js", "/static/masks.js"):
            with self.subTest(path=path):
                response = self.client.get(path)
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.mimetype, "text/javascript")
                finally:
                    response.close()

    def test_backup_is_consistent_and_never_overwrites(self):
        target = os.path.join(self.temp.name, "backup.sqlite3")
        backup_one(self.tenant_path, target)
        db = _connect(target)
        try:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM products").fetchone()[0], 1)
        finally:
            db.close()
        with self.assertRaises(FileExistsError):
            backup_one(self.tenant_path, target)


    def test_admin_can_update_company_annual_limit_with_audit(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
            company_id = create_company(self.app, "Loja Limite", "", 8100000)
        self.login("master@example.com")

        page = self.client.get(f"/admin/companies/{company_id}/limit")
        self.assertEqual(page.status_code, 200)
        self.assertIn("R$ 81.000,00", page.get_data(as_text=True))

        listing = self.client.get("/admin/companies")
        self.assertEqual(listing.status_code, 200)
        self.assertIn('name="annual_limit"', listing.get_data(as_text=True))

        response = self.post(f"/admin/companies/{company_id}/limit", {"annual_limit": "150000,00"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            limit = master_db().execute(
                "SELECT annual_limit_cents FROM companies WHERE id=?", (company_id,)
            ).fetchone()[0]
            entry = master_db().execute(
                "SELECT company_id,action,detail FROM audit_log WHERE action='COMPANY_LIMIT_UPDATED' ORDER BY id DESC"
            ).fetchone()
        self.assertEqual(limit, 15_000_000)
        self.assertEqual(entry["company_id"], company_id)
        self.assertEqual(entry["detail"], "limite 8100000 -> 15000000")

        response = self.post(f"/admin/companies/{company_id}/limit", {"annual_limit": "0"})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            unchanged = master_db().execute(
                "SELECT annual_limit_cents FROM companies WHERE id=?", (company_id,)
            ).fetchone()[0]
        self.assertEqual(unchanged, 15_000_000)

    def test_store_manager_cannot_change_company_annual_limit(self):
        self.login()
        self.client.get("/dashboard")
        response = self.post(f"/admin/companies/{self.company}/limit", {"annual_limit": "1"})
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            limit = master_db().execute(
                "SELECT annual_limit_cents FROM companies WHERE id=?", (self.company,)
            ).fetchone()[0]
        self.assertEqual(limit, 8100000)


    def test_admin_opens_company_users_shortcut(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
            company_id = create_company(self.app, "Loja Usuarios", "", 8100000)
        self.login("master@example.com")
        self.client.get("/admin/companies")
        response = self.post(f"/admin/companies/{company_id}/select", {"next": "users"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/admin/users"))
        page = self.client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Usuários", page.get_data(as_text=True))


    def test_admin_changes_user_role_and_revokes_sessions(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
            company_id = create_company(self.app, "Loja Perfis", "", 8100000)
            add_user("Vendedor Um", "vendedor1@example.com", PASSWORD, "VENDEDOR", company_id)
            user_id = master_db().execute("SELECT id FROM users WHERE email='vendedor1@example.com'").fetchone()[0]

        vendor = self.app.test_client()
        vendor.get("/login")
        with vendor.session_transaction() as saved:
            token = saved["csrf_token"]
        response = vendor.post("/login", data={"email": "vendedor1@example.com", "password": PASSWORD, "csrf_token": token})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(master_db().execute("SELECT COUNT(*) FROM auth_sessions WHERE user_id=?", (user_id,)).fetchone()[0], 1)

        self.login("master@example.com")
        self.client.get("/admin/companies")
        self.post(f"/admin/companies/{company_id}/select", {"next": "users"})
        page = self.client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="role"', page.get_data(as_text=True))

        response = self.post(f"/admin/users/{user_id}/role", {"role": "LOJA"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(master_db().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()[0], "LOJA")
            self.assertEqual(master_db().execute("SELECT COUNT(*) FROM auth_sessions WHERE user_id=?", (user_id,)).fetchone()[0], 0)
            entry = master_db().execute(
                "SELECT company_id,detail FROM audit_log WHERE action='USER_ROLE_UPDATED' ORDER BY id DESC"
            ).fetchone()
        self.assertEqual(entry["company_id"], company_id)
        self.assertEqual(entry["detail"], f"user={user_id}; VENDEDOR -> LOJA")

        self.post(f"/admin/users/{user_id}/role", {"role": "ADMIN"})
        with self.app.app_context():
            self.assertEqual(master_db().execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()[0], "LOJA")

    def test_store_manager_cannot_change_user_role(self):
        self.login()
        self.client.get("/dashboard")
        response = self.post(f"/admin/users/{self.seller_id}/role", {"role": "LOJA"})
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            role = master_db().execute("SELECT role FROM users WHERE id=?", (self.seller_id,)).fetchone()[0]
        self.assertEqual(role, "VENDEDOR")


    def test_new_company_owner_is_created_as_admin_loja(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
        self.login("master@example.com")
        self.client.get("/admin/companies/new")
        response = self.post("/admin/companies/new", {
            "name": "Loja Nova", "document": "", "annual_limit": "81000",
            "owner_name": "Dono Novo", "owner_email": "dono@example.com",
            "owner_password": PASSWORD,
        })
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            owner = master_db().execute(
                "SELECT u.role FROM users u JOIN companies c ON c.id=u.company_id "
                "WHERE c.name='Loja Nova' AND u.email='dono@example.com'"
            ).fetchone()
        self.assertIsNotNone(owner)
        self.assertEqual(owner["role"], "ADMIN_LOJA")


    def test_admin_loja_can_update_own_limit_only(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
            own = create_company(self.app, "Loja Admin", "", 8100000)
            other = create_company(self.app, "Loja Alheia", "", 8100000)
            add_user("Admin Loja", "adminloja@example.com", PASSWORD, "ADMIN_LOJA", own)
            admin_loja_id = master_db().execute(
                "SELECT id FROM users WHERE email='adminloja@example.com'").fetchone()[0]

        response = self.login("adminloja@example.com")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/dashboard"))
        with self.client.session_transaction() as saved:
            self.assertEqual(saved["user"]["role"], "ADMIN_LOJA")
            self.assertEqual(saved["company"]["id"], own)

        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn("Loja Admin", dashboard.get_data(as_text=True))

        page = self.client.get(f"/admin/companies/{own}/limit")
        self.assertEqual(page.status_code, 200)
        self.assertIn("MINHA LOJA", page.get_data(as_text=True))

        response = self.post(f"/admin/companies/{own}/limit", {"annual_limit": "96000,00"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/dashboard"))
        with self.app.app_context():
            limit = master_db().execute(
                "SELECT annual_limit_cents FROM companies WHERE id=?", (own,)).fetchone()[0]
            entry = master_db().execute(
                "SELECT user_id,company_id,action FROM audit_log "
                "WHERE action='COMPANY_LIMIT_UPDATED' ORDER BY id DESC").fetchone()
        self.assertEqual(limit, 9_600_000)
        self.assertEqual(entry["user_id"], admin_loja_id)
        self.assertEqual(entry["company_id"], own)

        response = self.post(f"/admin/companies/{other}/limit", {"annual_limit": "1000"})
        self.assertEqual(response.status_code, 403)
        with self.app.app_context():
            untouched = master_db().execute(
                "SELECT annual_limit_cents FROM companies WHERE id=?", (other,)).fetchone()[0]
        self.assertEqual(untouched, 8100000)

        self.assertEqual(self.client.get("/admin/companies").status_code, 403)
        self.assertEqual(self.client.get("/admin/companies/new").status_code, 403)
        self.assertEqual(self.post(f"/admin/companies/{other}/select").status_code, 403)


    def test_admin_loja_manages_only_loja_and_vendedor(self):
        with self.app.app_context():
            add_user("Admin Loja", "adminloja@example.com", PASSWORD, "ADMIN_LOJA", self.company)
            add_user("Outro Admin Loja", "adminloja2@example.com", PASSWORD, "ADMIN_LOJA", self.company)
            add_user("Loja Dois", "loja2@example.com", PASSWORD, "LOJA", self.company)
            add_user("Vendedor Dois", "vendedor2@example.com", PASSWORD, "VENDEDOR", self.company)
            ids = {row["email"]: row["id"] for row in master_db().execute(
                "SELECT id,email FROM users WHERE company_id=?", (self.company,)).fetchall()}
        self.login("adminloja@example.com")
        page = self.client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        body = page.get_data(as_text=True)
        self.assertNotIn('value="ADMIN_LOJA"', body)

        response = self.post("/admin/users", {
            "name": "Tentativa Admin", "email": "tentativa@example.com",
            "password": PASSWORD, "role": "ADMIN_LOJA"})
        self.assertEqual(response.status_code, 200)
        with self.app.app_context():
            self.assertIsNone(master_db().execute(
                "SELECT id FROM users WHERE email='tentativa@example.com'").fetchone())

        response = self.post(f"/admin/users/{ids['loja2@example.com']}/role", {"role": "VENDEDOR"})
        self.assertEqual(response.status_code, 302)
        response = self.post(f"/admin/users/{ids['vendedor2@example.com']}/role", {"role": "LOJA"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (ids["loja2@example.com"],)).fetchone()[0], "VENDEDOR")
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (ids["vendedor2@example.com"],)).fetchone()[0], "LOJA")

        self.post(f"/admin/users/{ids['adminloja@example.com']}/role", {"role": "LOJA"})
        self.post(f"/admin/users/{ids['adminloja2@example.com']}/role", {"role": "LOJA"})
        with self.app.app_context():
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (ids["adminloja@example.com"],)).fetchone()[0], "ADMIN_LOJA")
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (ids["adminloja2@example.com"],)).fetchone()[0], "ADMIN_LOJA")

        self.post(f"/admin/users/{ids['vendedor2@example.com']}/toggle")
        self.post(f"/admin/users/{ids['adminloja@example.com']}/toggle")
        self.post(f"/admin/users/{ids['adminloja2@example.com']}/toggle")
        with self.app.app_context():
            flags = {row["email"]: row["active"] for row in master_db().execute(
                "SELECT email,active FROM users WHERE id IN (?,?,?)",
                (ids["vendedor2@example.com"], ids["adminloja@example.com"],
                 ids["adminloja2@example.com"])).fetchall()}
            self.assertEqual(flags["vendedor2@example.com"], 0)
            self.assertEqual(flags["adminloja@example.com"], 1)
            self.assertEqual(flags["adminloja2@example.com"], 1)
            outsider_id = master_db().execute(
                "SELECT id FROM users WHERE email='outro@example.com'").fetchone()[0]

        self.post(f"/admin/users/{outsider_id}/toggle")
        with self.app.app_context():
            self.assertEqual(master_db().execute(
                "SELECT active FROM users WHERE id=?", (outsider_id,)).fetchone()[0], 1)


    def test_master_promotes_and_demotes_admin_loja(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
        manager = self.app.test_client()
        manager.get("/login")
        with manager.session_transaction() as saved:
            token = saved["csrf_token"]
        self.assertEqual(manager.post("/login", data={
            "email": "gestor@example.com", "password": PASSWORD, "csrf_token": token}).status_code, 302)

        self.login("master@example.com")
        self.client.get("/admin/companies")
        self.post(f"/admin/companies/{self.company}/select", {"next": "users"})
        page = self.client.get("/admin/users")
        self.assertEqual(page.status_code, 200)
        self.assertIn('value="ADMIN_LOJA"', page.get_data(as_text=True))

        response = self.post(f"/admin/users/{self.manager_id}/role", {"role": "ADMIN_LOJA"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (self.manager_id,)).fetchone()[0], "ADMIN_LOJA")
            self.assertEqual(master_db().execute(
                "SELECT COUNT(*) FROM auth_sessions WHERE user_id=?", (self.manager_id,)).fetchone()[0], 0)
            entry = master_db().execute(
                "SELECT company_id,detail FROM audit_log WHERE action='USER_ROLE_UPDATED' "
                "ORDER BY id DESC").fetchone()
        self.assertEqual(entry["company_id"], self.company)
        self.assertEqual(entry["detail"], f"user={self.manager_id}; LOJA -> ADMIN_LOJA")

        response = self.post(f"/admin/users/{self.manager_id}/role", {"role": "LOJA"})
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            self.assertEqual(master_db().execute(
                "SELECT role FROM users WHERE id=?", (self.manager_id,)).fetchone()[0], "LOJA")


    def test_migration_accepts_admin_loja_and_preserves_data(self):
        path = os.path.join(self.temp.name, "legacy-master.sqlite3")
        legacy = sqlite3.connect(path)
        try:
            legacy.executescript("""
                PRAGMA foreign_keys=ON;
                CREATE TABLE companies (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, document TEXT,
                    db_key TEXT NOT NULL UNIQUE,
                    annual_limit_cents INTEGER NOT NULL DEFAULT 8100000,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('ADMIN','LOJA','VENDEDOR')),
                    company_id INTEGER REFERENCES companies(id),
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    expires_at REAL NOT NULL, last_seen REAL
                );
            """)
            legacy.execute("INSERT INTO companies(id,name,db_key) VALUES(1,'Loja Legada','loja_legada')")
            legacy.execute("INSERT INTO users(id,name,email,password_hash,role,company_id) "
                           "VALUES(1,'Gestor Legado','gestor@legado.com','hash','LOJA',1)")
            legacy.execute("INSERT INTO auth_sessions(token_hash,user_id,expires_at,last_seen) "
                           "VALUES('token',1,9999999999,0)")
            legacy.commit()
        finally:
            legacy.close()

        init_master(SimpleNamespace(config={"MASTER_DB": path}))

        db = _connect(path)
        try:
            self.assertIn("ADMIN_LOJA", db.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0], 1)
            db.execute("INSERT INTO users(id,name,email,password_hash,role,company_id) "
                       "VALUES(2,'Novo Admin','novo@legado.com','hash','ADMIN_LOJA',1)")
            db.commit()
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            db.close()

        backup_dir = os.path.join(self.temp.name, "backups")
        self.assertEqual(len(os.listdir(backup_dir)), 1)
        init_master(SimpleNamespace(config={"MASTER_DB": path}))
        self.assertEqual(len(os.listdir(backup_dir)), 1)

    def test_pos_buttons_are_real_submits_and_script_is_versioned(self):
        self.login()
        body = self.client.get("/sales/").get_data(as_text=True)
        self.assertIn('type="submit" id="completeSale"', body)
        self.assertIn('formaction="/orders/new"', body)
        self.assertIn("formnovalidate", body)
        self.assertIn("pos.js?v=", body)
        with open(os.path.join(self.app.static_folder, "pos.js"), encoding="utf-8") as handle:
            script = handle.read()
        # O seletor antigo devolvia None e derrubava toda a inicialização do PDV.
        self.assertNotIn('''querySelector('button[type="submit"]')''', script)
        self.assertIn("initSubmit", script)

    def test_order_form_post_creates_pending_order_without_stock_change(self):
        self.login()
        self.client.get("/sales/")
        stock_before, sales_before = self.stock_and_sales()
        response = self.post("/orders/new", {
            "items": json.dumps([{"id": 1, "qty": 3}]),
            "discount": "2,00",
            "client_id": "",
            "notes": "Conferir na entrega",
        })
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.headers["Location"].endswith("?print=1"))
        self.assertEqual(self.stock_and_sales(), (stock_before, sales_before))

        order = self.tenant_row("SELECT * FROM orders")
        self.assertEqual(order["status"], "OPEN")
        self.assertEqual(order["subtotal_cents"], 3000)
        self.assertEqual(order["discount_cents"], 200)
        self.assertEqual(order["total_cents"], 2800)
        self.assertEqual(order["notes"], "Conferir na entrega")

        printed = self.client.get(response.headers["Location"])
        printed_body = printed.get_data(as_text=True)
        self.assertIn(order["order_code"], printed_body)
        self.assertIn("Aguardando pagamento", printed_body)
        self.assertIn("receipt.js?v=", printed_body)
        self.assertIn(
            order["order_code"],
            self.client.get("/orders/").get_data(as_text=True),
        )

        pos_body = self.client.get(
            "/sales/", query_string={"order": order["id"]}
        ).get_data(as_text=True)
        self.assertIn("Reimprimir pedido", pos_body)
        # Sem o botão de gerar, a conversão não cria um segundo pedido.
        self.assertNotIn('id="saveOrder"', pos_body)
        # A cesta pré-carregada precisa ser JSON válido dentro do atributo.
        self.assertIn('''value='[{"id": 1''', pos_body)

    def test_order_form_error_returns_filled_pos_and_saves_nothing(self):
        self.login()
        self.client.get("/sales/")
        stock_before, sales_before = self.stock_and_sales()
        response = self.post("/orders/new", {
            "items": json.dumps([{"id": 1, "qty": 99}]),
            "discount": "0",
            "client_id": "",
            "notes": "Manter observação",
        })
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Produto indisponível", body)
        self.assertIn("Manter observação", body)
        self.assertIn('''value='[{"id": 1''', body)
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM orders")[0], 0)
        self.assertEqual(self.stock_and_sales(), (stock_before, sales_before))

        over = self.post("/orders/new", {
            "items": json.dumps([{"id": 1, "qty": 1}]),
            "discount": "999,00",
            "client_id": "",
            "notes": "",
        })
        over_body = over.get_data(as_text=True)
        self.assertIn("Desconto acima do subtotal", over_body)
        self.assertIn('value="999,00"', over_body)
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM orders")[0], 0)

    def test_order_json_endpoint_is_kept_for_compatibility(self):
        self.login()
        self.client.get("/sales/")
        created = self.client.post(
            "/orders/new",
            json={"items": [{"id": 1, "qty": 1}]},
            headers={"X-CSRF-Token": self.token()},
        )
        self.assertEqual(created.status_code, 200)
        payload = created.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(self.tenant_row("SELECT status FROM orders")[0], "OPEN")

    def test_order_form_rejects_untrusted_origin(self):
        self.login()
        self.client.get("/sales/")
        response = self.client.post(
            "/orders/new",
            data={"items": json.dumps([{"id": 1, "qty": 1}]), "csrf_token": self.token()},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.tenant_row("SELECT COUNT(*) FROM orders")[0], 0)

    def test_google_login_creates_customer_and_starts_session(self):
        info = {
            "sub": "google-sub-1", "email": "cliente.google@example.com",
            "email_verified": True, "name": "Cliente Google",
            "iss": "https://accounts.google.com",
        }
        with patch("app.cliente_api._verify_google_credential", return_value=info):
            response = self.client.post("/api/cliente/google",
                                        json={"credential": "fake-token"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["ok"])
        with self.app.app_context():
            row = master_db().execute(
                "SELECT id, nome, email, google_sub, senha_hash FROM clientes_pwa WHERE email=?",
                ("cliente.google@example.com",),
            ).fetchone()
        self.assertEqual(row["nome"], "Cliente Google")
        self.assertEqual(row["google_sub"], "google-sub-1")
        self.assertTrue(row["senha_hash"])
        with self.client.session_transaction() as saved:
            self.assertEqual(saved["customer_id"], row["id"])

    def test_google_login_links_existing_account_only_once(self):
        self.master_change(
            "INSERT INTO clientes_pwa(nome,email,senha_hash) VALUES(?,?,?)",
            ("Cliente Antigo", "cliente.antigo@example.com",
             "pbkdf2:sha256:600000$dummy$" + "0" * 64),
        )
        info = {
            "sub": "google-sub-2", "email": "cliente.antigo@example.com",
            "email_verified": True, "name": "Nome Google",
            "iss": "accounts.google.com",
        }
        with patch("app.cliente_api._verify_google_credential", return_value=info):
            first = self.client.post("/api/cliente/google", json={"credential": "a"})
            second = self.client.post("/api/cliente/google", json={"credential": "b"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        with self.app.app_context():
            rows = master_db().execute(
                "SELECT nome, google_sub FROM clientes_pwa WHERE email=?",
                ("cliente.antigo@example.com",),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["google_sub"], "google-sub-2")
        self.assertEqual(rows[0]["nome"], "Cliente Antigo")

    def test_google_login_rejects_conflicting_google_account(self):
        self.master_change(
            "INSERT INTO clientes_pwa(nome,email,senha_hash,google_sub) VALUES(?,?,?,?)",
            ("Cliente", "cliente.vinculado@example.com", "hash", "google-sub-original"),
        )
        info = {
            "sub": "google-sub-diferente", "email": "cliente.vinculado@example.com",
            "email_verified": True, "name": "Outro",
            "iss": "https://accounts.google.com",
        }
        with patch("app.cliente_api._verify_google_credential", return_value=info):
            response = self.client.post("/api/cliente/google", json={"credential": "x"})
        self.assertEqual(response.status_code, 409)
        with self.app.app_context():
            sub = master_db().execute(
                "SELECT google_sub FROM clientes_pwa WHERE email=?",
                ("cliente.vinculado@example.com",),
            ).fetchone()[0]
        self.assertEqual(sub, "google-sub-original")

    def test_google_login_requires_configuration_and_valid_token(self):
        with patch.dict(self.app.config, {"GOOGLE_OAUTH_CLIENT_ID": ""}):
            response = self.client.post("/api/cliente/google", json={"credential": "x"})
        self.assertEqual(response.status_code, 503)
        with patch("app.cliente_api._verify_google_credential",
                   side_effect=ValueError("token invalido")):
            response = self.client.post("/api/cliente/google", json={"credential": "x"})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.post("/api/cliente/google", json={}).status_code, 400)

    def test_google_login_does_not_reveal_disabled_account(self):
        self.master_change(
            "INSERT INTO clientes_pwa(nome,email,senha_hash,ativo) VALUES(?,?,?,0)",
            ("Bloqueado", "cliente.bloqueado@example.com", "hash"),
        )
        info = {
            "sub": "google-sub-3", "email": "cliente.bloqueado@example.com",
            "email_verified": True, "name": "Bloqueado",
            "iss": "https://accounts.google.com",
        }
        with patch("app.cliente_api._verify_google_credential", return_value=info):
            response = self.client.post("/api/cliente/google", json={"credential": "x"})
        self.assertEqual(response.status_code, 403)

    def test_cadastro_completo_cria_conta_e_registra_consentimento(self):
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        dados = {
            "nome": "Cliente Novo",
            "email": "cliente.novo@example.com",
            "senha": PASSWORD,
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua B, 10 - Centro",
            "db_key": self._db_key(self.company),
            "lgpd_consent": True,
        }

        sem_consentimento = dict(dados)
        sem_consentimento.pop("lgpd_consent")
        self.assertEqual(
            self.client.post("/api/cliente/cadastro", json=sem_consentimento).status_code,
            400,
        )

        criado = self.client.post("/api/cliente/cadastro", json=dados)
        self.assertEqual(criado.status_code, 201)
        self.assertTrue(criado.get_json()["ok"])
        self.assertEqual(criado.get_json()["email"], dados["email"])

        duplicado = self.client.post("/api/cliente/cadastro", json=dados)
        self.assertEqual(duplicado.status_code, 409)

        with self.client.session_transaction() as sess:
            self.assertNotIn("customer_id", sess)

        with self.app.app_context():
            row = master_db().execute(
                "SELECT cpf_cnpj, telefone, endereco_entrega, empresa_id, "
                "lgpd_consent, lgpd_consent_at FROM clientes_pwa WHERE email=?",
                (dados["email"],),
            ).fetchone()
            self.assertEqual(row["cpf_cnpj"], "12345678901")
            self.assertEqual(row["telefone"], dados["telefone"])
            self.assertEqual(row["endereco_entrega"], dados["endereco_entrega"])
            self.assertEqual(row["empresa_id"], self.company)
            self.assertEqual(row["lgpd_consent"], 1)
            self.assertIsNotNone(row["lgpd_consent_at"])

    def _google_login(self, email="cliente.link@example.com", sub="google-sub-link"):
        info = {
            "sub": sub, "email": email, "email_verified": True,
            "name": "Cliente Link", "iss": "https://accounts.google.com",
        }
        with patch("app.cliente_api._verify_google_credential", return_value=info):
            return self.client.post("/api/cliente/google", json={"credential": "x"})

    def _db_key(self, company_id):
        with self.app.app_context():
            return master_db().execute(
                "SELECT db_key FROM companies WHERE id=?", (company_id,)
            ).fetchone()[0]

    def test_pwa_store_link_opens_login_on_that_store(self):
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        response = self.client.get(f"/pwa/loja/{key}")
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"loja={key}", response.headers["Location"])

        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=0 WHERE id=?", (self.company,))
        disabled = self.client.get(f"/pwa/loja/{key}")
        self.assertEqual(disabled.status_code, 302)
        self.assertIn("loja_indisponivel=1", disabled.headers["Location"])

        unknown = self.client.get("/pwa/loja/loja-inexistente")
        self.assertEqual(unknown.status_code, 302)
        self.assertIn("loja_indisponivel=1", unknown.headers["Location"])

    def test_customer_links_store_and_can_order(self):
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))

        response = self.client.post("/api/cliente/empresa", json={"db_key": key})
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["loja"]["id"], self.company)

        with self.client.session_transaction() as saved:
            self.assertEqual(saved["customer_empresa_id"], self.company)

        with self.app.app_context():
            row = master_db().execute(
                "SELECT id, empresa_id FROM clientes_pwa WHERE email=?",
                ("cliente.link@example.com",),
            ).fetchone()
            self.assertEqual(row["empresa_id"], self.company)
            audit = master_db().execute(
                "SELECT detail FROM audit_log WHERE user_id=? "
                "AND action='PWA_EMPRESA_SELECIONADA'", (row["id"],),
            ).fetchone()
            self.assertIsNotNone(audit)
            customer_id = row["id"]

        # Sem cadastro completo o pedido e recusado.
        bloqueado = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(bloqueado.status_code, 403)
        self.assertEqual(bloqueado.get_json()["codigo"], "CADASTRO_INCOMPLETO")

        completado = self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        })
        self.assertEqual(completado.status_code, 200)
        self.assertTrue(completado.get_json()["cliente"]["perfil_completo"])

        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(pedido.status_code, 201)
        self.assertTrue(pedido.get_json()["ok"])
        self.assertEqual(
            self.tenant_row(
                "SELECT COUNT(*) FROM pedidos_pwa WHERE cliente_id=?", (customer_id,)
            )[0], 1,
        )

    def test_pedido_pwa_registra_tipo_de_consumo(self):
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)

        # Consumo na loja: não exige endereço na finalização e usa o telefone do cadastro.
        na_loja = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
            "tipo_consumo": "LOJA",
            "cliente_nome": "Cliente Link",
        })
        self.assertEqual(na_loja.status_code, 201)
        self.assertEqual(na_loja.get_json()["pedido"]["tipo_consumo"], "LOJA")
        pedido = self.tenant_row(
            "SELECT tipo_consumo, cliente_nome, cliente_telefone, endereco_entrega "
            "FROM pedidos_pwa WHERE codigo=?",
            (na_loja.get_json()["pedido"]["codigo"],),
        )
        self.assertEqual(pedido["tipo_consumo"], "LOJA")
        self.assertEqual(pedido["endereco_entrega"], "")
        self.assertEqual(pedido["cliente_nome"], "Cliente Link")
        self.assertEqual(pedido["cliente_telefone"], "(11) 99999-8888")

        # Entrega: usa nome, telefone e endereço informados no checkout.
        entrega = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "DINHEIRO",
            "tipo_consumo": "ENTREGA",
            "cliente_nome": "Cliente Link",
            "cliente_telefone": "(11) 97777-6666",
            "endereco_entrega": "Rua B, 45 - Jardins",
        })
        self.assertEqual(entrega.status_code, 201)
        pedido = self.tenant_row(
            "SELECT tipo_consumo, cliente_telefone, endereco_entrega "
            "FROM pedidos_pwa WHERE codigo=?",
            (entrega.get_json()["pedido"]["codigo"],),
        )
        self.assertEqual(pedido["tipo_consumo"], "ENTREGA")
        self.assertEqual(pedido["cliente_telefone"], "(11) 97777-6666")
        self.assertEqual(pedido["endereco_entrega"], "Rua B, 45 - Jardins")

        invalido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
            "tipo_consumo": "RETIRADA",
        })
        self.assertEqual(invalido.status_code, 400)

        # A loja vê o tipo de consumo na listagem dos pedidos.
        self.login()
        resposta = self.client.get("/pwa/pedidos")
        self.assertEqual(resposta.status_code, 200)
        self.assertIn(b"Na loja", resposta.data)

    def test_gestor_configura_foto_e_complementos_do_produto(self):
        self.login()
        self.client.get("/products")
        png = b"\x89PNG\r\n\x1a\n" + b"conteudo-de-teste"
        saved = self.post("/products/save", data={
            "sku": "FOTO1", "name": "Produto com foto", "category": "Bebidas",
            "price": "10,00", "cost": "0", "stock": "3", "min_stock": "0",
            "image": (io.BytesIO(png), "foto.png", "image/png"),
        })
        self.assertEqual(saved.status_code, 302)
        produto = self.tenant_row("SELECT image_path FROM products WHERE sku='FOTO1'")
        self.assertTrue(produto["image_path"].endswith(".png"))
        chave = self._db_key(self.company)
        imagem = self.client.get(
            f"/produtos-imagens/{chave}/{produto['image_path']}"
        )
        self.assertEqual(imagem.status_code, 200)
        imagem.close()
        invalida = self.post("/products/save", data={
            "sku": "FOTO2", "name": "Imagem inválida", "price": "10,00",
            "stock": "1", "image": (io.BytesIO(png), "foto.gif", "image/gif"),
        })
        self.assertEqual(invalida.status_code, 302)
        self.assertIsNone(self.tenant_row("SELECT id FROM products WHERE sku='FOTO2'"))

        criado = self.post("/products/1/option-groups", data={
            "name": "Ponto da carne", "min_options": "0", "max_options": "1",
        })
        self.assertEqual(criado.status_code, 302)
        grupo = self.tenant_row(
            "SELECT id FROM product_option_groups WHERE product_id=1"
        )
        self.assertIsNotNone(grupo)
        self.assertEqual(
            self.post(
                f"/products/option-groups/{grupo['id']}/options",
                data={"name": "Ao ponto"},
            ).status_code,
            302,
        )
        self.assertIsNotNone(
            self.tenant_row(
                "SELECT id FROM product_options WHERE group_id=?", (grupo["id"],)
            )
        )
        edicao = self.client.get("/products?edit=1")
        self.assertEqual(edicao.status_code, 200)
        self.assertIn(b"Complementos / ingredientes", edicao.data)
        self.assertIn(b"Ao ponto", edicao.data)
        self.assertEqual(
            self.post(
                f"/products/option-groups/{grupo['id']}/deactivate"
            ).status_code,
            302,
        )
        self.assertIsNone(
            self.tenant_row(
                "SELECT id FROM product_option_groups WHERE id=? AND active=1",
                (grupo["id"],),
            )
        )

    def test_admin_ve_complementos_dos_itens_do_pedido(self):
        with self.app.app_context():
            db = _connect(self.tenant_path)
            try:
                db.execute(
                    "INSERT INTO pedidos_pwa(codigo,cliente_id,status,total_cents,"
                    "forma_pagamento_prevista,endereco_entrega) "
                    "VALUES('PWA-COMPLEMENTO',1,'PENDENTE',1000,'PIX','Rua A, 1')"
                )
                pedido_id = db.execute(
                    "SELECT id FROM pedidos_pwa WHERE codigo='PWA-COMPLEMENTO'"
                ).fetchone()[0]
                db.execute(
                    "INSERT INTO itens_pedido_pwa(pedido_id,produto_id,produto_nome,qty,"
                    "preco_unitario_cents,linha_total_cents,opcoes_json) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (pedido_id, 1, "Produto", 1, 1000, 1000,
                     '[{"id":1,"grupo":"Adicionais","nome":"Sem cebola"}]'),
                )
                db.commit()
            finally:
                db.close()
        self.login()
        pagina = self.client.get("/pwa/pedidos")
        self.assertEqual(pagina.status_code, 200)
        self.assertIn(b"Sem cebola", pagina.data)

    def test_catalogo_oculta_sem_estoque_e_expoe_complementos(self):
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,)
        )
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code,
            200,
        )
        with self.app.app_context():
            db = _connect(self.tenant_path)
            try:
                db.execute(
                    "INSERT INTO products(sku,name,category,price_cents,stock) "
                    "VALUES('ESGOTADO','Sem estoque','Bebidas',500,0)"
                )
                cursor = db.execute(
                    "INSERT INTO product_option_groups"
                    "(product_id,name,required,min_options,max_options) "
                    "VALUES(1,'Adicionais',1,1,2)"
                )
                db.execute(
                    "INSERT INTO product_options(group_id,name) VALUES(?,?)",
                    (cursor.lastrowid, "Sem cebola"),
                )
                db.commit()
            finally:
                db.close()

        resposta = self.client.get(
            f"/api/cliente/produtos?empresa_id={self.company}"
        )
        self.assertEqual(resposta.status_code, 200)
        produtos = resposta.get_json()["produtos"]
        self.assertNotIn("Sem estoque", [p["nome"] for p in produtos])
        produto = next(p for p in produtos if p["id"] == 1)
        self.assertNotIn("estoque", produto)
        self.assertEqual(produto["imagem_url"], "")
        self.assertEqual(produto["opcoes"][0]["nome"], "Adicionais")
        self.assertEqual(produto["opcoes"][0]["itens"][0]["nome"], "Sem cebola")

    def test_pedido_valida_e_guarda_complementos_sem_cobrar_deles(self):
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,)
        )
        self.client.post("/api/cliente/empresa", json={"db_key": key})
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01", "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)
        with self.app.app_context():
            db = _connect(self.tenant_path)
            try:
                cursor = db.execute(
                    "INSERT INTO product_option_groups"
                    "(product_id,name,required,min_options,max_options) "
                    "VALUES(1,'Adicionais',1,1,2)"
                )
                db.execute(
                    "INSERT INTO product_options(group_id,name) VALUES(?,?)",
                    (cursor.lastrowid, "Sem cebola"),
                )
                db.commit()
            finally:
                db.close()
        opcao_id = self.tenant_row("SELECT id FROM product_options")["id"]

        sem_opcao = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1, "opcoes": []}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(sem_opcao.status_code, 400)
        self.assertIn("Adicionais", sem_opcao.get_json()["erro"])

        estranha = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1, "opcoes": [999999]}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(estranha.status_code, 400)

        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 2, "opcoes": [opcao_id]}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]
        self.assertEqual(pedido.get_json()["pedido"]["total_cents"], 2000)
        item = self.tenant_row(
            "SELECT opcoes_json, preco_unitario_cents FROM itens_pedido_pwa "
            "ORDER BY id DESC LIMIT 1"
        )
        self.assertEqual(item["preco_unitario_cents"], 1000)
        self.assertEqual(json.loads(item["opcoes_json"])[0]["nome"], "Sem cebola")

        detalhe = self.client.get(f"/api/cliente/pedidos/{pedido_id}").get_json()
        self.assertEqual(
            detalhe["pedido"]["itens"][0]["opcoes"][0]["id"], opcao_id
        )
        recompra = self.client.post(
            f"/api/cliente/pedidos/{pedido_id}/recomprar"
        ).get_json()
        self.assertEqual(
            recompra["itens"][0]["opcoes"][0]["id"], opcao_id
        )

    def test_cliente_so_altera_e_cancela_pedido_pendente(self):
        """Cliente só mexe em pedido pendente; loja cancela pedidos já aceitos."""
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)

        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]

        # Enquanto está PENDENTE o cliente pode alterar e cancelar.
        alterado = self.client.put(f"/api/cliente/pedidos/{pedido_id}", json={
            "itens": [{"produto_id": 1, "qty": 2}],
            "forma_pagamento_prevista": "DINHEIRO",
            "observacoes": "Troco para 50",
            "tipo_consumo": "ENTREGA",
            "cliente_nome": "Cliente Link",
            "cliente_telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        })
        self.assertEqual(alterado.status_code, 200)
        self.assertTrue(alterado.get_json()["ok"])
        self.assertEqual(
            self.tenant_row(
                "SELECT total_cents, qty FROM pedidos_pwa p "
                "JOIN itens_pedido_pwa i ON i.pedido_id=p.id WHERE p.id=?",
                (pedido_id,),
            )["total_cents"], 2000)

        # Após aceite da loja, o cliente não pode mais mexer no pedido.
        self.login()
        self.client.get("/pwa/pedidos")
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/aceitar", data={"motivo": ""}).status_code,
            302,
        )
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "ACEITO",
        )
        # Volta a sessão do cliente para verificar a regra de bloqueio.
        self.assertEqual(self._google_login().status_code, 200)
        bloqueado = self.client.put(f"/api/cliente/pedidos/{pedido_id}", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(bloqueado.status_code, 400)
        self.assertIn("não aceitos", bloqueado.get_json()["erro"].lower())

        # A loja pode cancelar pedido aceito; o cliente não pode.
        cancelado_cliente = self.client.post(f"/api/cliente/pedidos/{pedido_id}/cancelar")
        self.assertEqual(cancelado_cliente.status_code, 400)
        self.login()
        self.client.get("/pwa/pedidos")
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/cancelar",
                      data={"motivo": "Cliente desistiu"}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "CANCELADO",
        )

        # Pedido ainda pendente: a loja recusa (não cancela) e o cliente cancela.
        self.assertEqual(self._google_login().status_code, 200)
        pendente = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
        })
        self.assertEqual(pendente.status_code, 201)
        pendente_id = pendente.get_json()["pedido"]["id"]
        # O login da loja troca a sessão; refazemos o login da loja para
        # verificar que, pendente, apenas o cliente pode cancelar pelo app.
        self.login()
        self.client.get("/pwa/pedidos")
        self.post(f"/pwa/pedidos/{pendente_id}/cancelar", data={"motivo": "Teste"})
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pendente_id,))["status"],
            "PENDENTE",
        )
        self.assertEqual(self._google_login().status_code, 200)
        cancelado = self.client.post(f"/api/cliente/pedidos/{pendente_id}/cancelar")
        self.assertEqual(cancelado.status_code, 200)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pendente_id,))["status"],
            "CANCELADO",
        )

    def test_pwa_cliente_ve_status_atualizado_ate_entrega(self):
        """O status gravado pela loja aparece na listagem do cliente."""
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)

        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
            "tipo_consumo": "LOJA",
            "cliente_nome": "Cliente Link",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]

        self.login()
        self.client.get("/pwa/pedidos")
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/aceitar", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "ACEITO",
        )
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/preparo", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "EM_PREPARACAO",
        )
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/pronto", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "PRONTO",
        )
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/entregar", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "AGUARDANDO_PAGAMENTO",
        )

        self.assertEqual(self._google_login().status_code, 200)
        lista = self.client.get("/api/cliente/pedidos")
        self.assertEqual(lista.status_code, 200)
        self.assertEqual(lista.get_json()["pedidos"][0]["status"], "AGUARDANDO_PAGAMENTO")
        detalhe = self.client.get(f"/api/cliente/pedidos/{pedido_id}")
        self.assertEqual(detalhe.get_json()["pedido"]["status"], "AGUARDANDO_PAGAMENTO")

    def test_pwa_pagamento_confirmado_unifica_venda_no_dashboard(self):
        """Pagamento confirmado no PDV gera uma única venda PWA com estoque/caixa."""
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)
        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 2}],
            "forma_pagamento_prevista": "PIX",
            "tipo_consumo": "LOJA",
            "cliente_nome": "Cliente PWA Unificado",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]
        estoque_antes = self.tenant_row("SELECT stock FROM products WHERE id=1")["stock"]

        self.login()
        self.client.get("/pwa/pedidos")
        for acao in ("aceitar", "preparo", "pronto", "entregar"):
            self.assertEqual(
                self.post(f"/pwa/pedidos/{pedido_id}/{acao}", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "AGUARDANDO_PAGAMENTO",
        )

        # Sem caixa aberto, a confirmação é bloqueada.
        db = _connect(self.tenant_path)
        db.execute("UPDATE cash_sessions SET status='CLOSED' WHERE id=1")
        db.commit()
        db.close()
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/confirmar-pagamento",
                      data={"method": "PIX"}).status_code, 302)
        self.assertIsNone(
            self.tenant_row("SELECT id FROM sales WHERE source='PWA' AND origin_pwa_pedido_id=?",
                            (pedido_id,)))

        db = _connect(self.tenant_path)
        db.execute("UPDATE cash_sessions SET status='OPEN' WHERE id=1")
        db.commit()
        db.close()
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/confirmar-pagamento",
                      data={"method": "PIX"}).status_code, 302)
        venda = self.tenant_row(
            "SELECT * FROM sales WHERE source='PWA' AND origin_pwa_pedido_id=?", (pedido_id,))
        self.assertIsNotNone(venda)
        self.assertEqual(venda["status"], "COMPLETED")
        self.assertEqual(venda["cash_id"], 1)
        self.assertEqual(venda["pwa_cliente_nome"], "Cliente PWA Unificado")
        self.assertEqual(
            self.tenant_row("SELECT COUNT(*) AS n FROM sales WHERE source='PWA' "
                            "AND origin_pwa_pedido_id=?", (pedido_id,))["n"], 1)
        pagamento = self.tenant_row(
            "SELECT method, amount_cents FROM payments WHERE sale_id=?", (venda["id"],))
        self.assertEqual(pagamento["method"], "PIX")
        self.assertEqual(pagamento["amount_cents"], venda["total_cents"])
        self.assertEqual(
            self.tenant_row("SELECT COUNT(*) AS n FROM sale_items WHERE sale_id=?",
                            (venda["id"],))["n"], 1)
        self.assertEqual(
            self.tenant_row("SELECT stock FROM products WHERE id=1")["stock"],
            estoque_antes - 2)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "PAGAMENTO_CONFIRMADO",
        )

        # Confirmação repetida não gera nova venda.
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/confirmar-pagamento",
                      data={"method": "PIX"}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT COUNT(*) AS n FROM sales WHERE source='PWA' "
                            "AND origin_pwa_pedido_id=?", (pedido_id,))["n"], 1)

        # Dashboard e histórico passam a enxergar a venda PWA na mesma base.
        self.assertEqual(self.client.get("/dashboard").status_code, 200)
        historico = self.client.get("/sales/history")
        self.assertEqual(historico.status_code, 200)
        self.assertIn(venda["receipt_code"], historico.get_data(as_text=True))
        self.assertIn("PWA", historico.get_data(as_text=True))

        # Cancelamento da venda PWA segue o estorno do PDV e sincroniza o pedido.
        self.assertEqual(
            self.post(f"/sales/{venda['id']}/cancel", data={"note": "Estorno teste"}).status_code,
            302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "CANCELADO",
        )
        self.assertEqual(
            self.tenant_row("SELECT stock FROM products WHERE id=1")["stock"],
            estoque_antes,
        )

    def test_pwa_backfill_entregues_gera_venda_e_financeiro(self):
        """Backfill converte pedidos entregues antigos em venda com entrada financeira."""
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)
        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "DINHEIRO",
            "tipo_consumo": "LOJA",
            "cliente_nome": "Cliente Backfill",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]

        self.login()
        self.client.get("/pwa/pedidos")
        for acao in ("aceitar", "preparo", "pronto", "entregar"):
            self.assertEqual(
                self.post(f"/pwa/pedidos/{pedido_id}/{acao}", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "AGUARDANDO_PAGAMENTO",
        )

        # Executa backfill como gestor.
        self.assertEqual(
            self.post("/pwa/pedidos/backfill-vendas", data={}).status_code, 302)
        venda = self.tenant_row(
            "SELECT * FROM sales WHERE source='PWA' AND origin_pwa_pedido_id=?",
            (pedido_id,))
        self.assertIsNotNone(venda)
        self.assertEqual(venda["status"], "COMPLETED")
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "PAGAMENTO_CONFIRMADO",
        )

        # Entrada financeira registrada.
        lancamento = self.tenant_row(
            "SELECT * FROM financial_entries WHERE description LIKE ? AND kind='ENTRADA'",
            ("%Venda PWA " + venda["receipt_code"] + "%",))
        self.assertIsNotNone(lancamento)
        self.assertEqual(lancamento["amount_cents"], venda["total_cents"])

        # Backfill repetido nao duplica.
        self.assertEqual(
            self.post("/pwa/pedidos/backfill-vendas", data={}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT COUNT(*) AS n FROM sales WHERE source='PWA' "
                            "AND origin_pwa_pedido_id=?", (pedido_id,))["n"], 1)

    def test_pwa_avaliacao_somente_pagamento_confirmado(self):
        """Avaliacao so e permitida apos pagamento confirmado."""
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        self.assertEqual(self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        }).status_code, 200)
        pedido = self.client.post("/api/cliente/pedidos", json={
            "itens": [{"produto_id": 1, "qty": 1}],
            "forma_pagamento_prevista": "PIX",
            "tipo_consumo": "LOJA",
            "cliente_nome": "Cliente Avaliacao",
        })
        self.assertEqual(pedido.status_code, 201)
        pedido_id = pedido.get_json()["pedido"]["id"]

        self.login()
        self.client.get("/pwa/pedidos")
        for acao in ("aceitar", "preparo", "pronto", "entregar"):
            self.assertEqual(
                self.post(f"/pwa/pedidos/{pedido_id}/{acao}", data={}).status_code, 302)

        # Volta ao cliente: em AGUARDANDO_PAGAMENTO nao pode avaliar.
        self.assertEqual(self._google_login().status_code, 200)
        nao_pode = self.client.post(f"/api/cliente/pedidos/{pedido_id}/avaliacao", json={
            "estrelas": 5, "comentario": "muito bom",
        })
        self.assertEqual(nao_pode.status_code, 400)

        # Confirma pagamento no PDV.
        self.login()
        self.client.get("/pwa/pedidos")
        self.assertEqual(
            self.post(f"/pwa/pedidos/{pedido_id}/confirmar-pagamento",
                      data={"method": "PIX"}).status_code, 302)
        self.assertEqual(
            self.tenant_row("SELECT status FROM pedidos_pwa WHERE id=?", (pedido_id,))["status"],
            "PAGAMENTO_CONFIRMADO",
        )

        # Agora pode avaliar (re-vincula empresa apos login do gestor ter sobrescrito a sessao).
        self.assertEqual(self._google_login().status_code, 200)
        key = self._db_key(self.company)
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code, 200)
        pode = self.client.post(f"/api/cliente/pedidos/{pedido_id}/avaliacao", json={
            "estrelas": 5, "comentario": "otimo",
        })
        self.assertEqual(pode.status_code, 200, pode.get_data(as_text=True))

    def test_customer_store_binding_requires_login_and_enabled_store(self):
        key = self._db_key(self.other_company)
        anonymous = self.client.post("/api/cliente/empresa", json={"db_key": key})
        self.assertEqual(anonymous.status_code, 401)

        self.assertEqual(self._google_login().status_code, 200)
        with self.client.session_transaction() as saved:
            self.assertIsNone(saved.get("customer_empresa_id"))

        # A outra loja está com PWA desligado.
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={"db_key": key}).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                "/api/cliente/empresa", json={"db_key": "loja-inexistente"}
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post("/api/cliente/empresa", json={}).status_code, 400
        )
        with self.client.session_transaction() as saved:
            self.assertIsNone(saved["customer_empresa_id"])

    def test_customer_profile_update_requires_login_and_saves_fields(self):
        self.assertEqual(self.client.get("/api/cliente/perfil").status_code, 401)
        self.assertEqual(
            self.client.put("/api/cliente/perfil",
                            json={"telefone": "1199"}).status_code, 401,
        )

        email, sub = "perfil.google@example.com", "google-sub-perfil"
        self.assertEqual(self._google_login(email=email, sub=sub).status_code, 200)

        empty = self.client.get("/api/cliente/perfil")
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.get_json()["cliente"]["cpf_cnpj"], "")
        self.assertFalse(empty.get_json()["cliente"]["perfil_completo"])

        first_login = self._google_login(email=email, sub=sub)
        self.assertEqual(first_login.status_code, 200)
        self.assertFalse(first_login.get_json()["cliente"]["perfil_completo"])

        saved = self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "123.456.789-01",
            "telefone": "(11) 99999-8888",
            "endereco_entrega": "Rua A, 123 - Centro",
        })
        self.assertEqual(saved.status_code, 200)
        cliente = saved.get_json()["cliente"]
        self.assertEqual(cliente["cpf_cnpj"], "12345678901")
        self.assertEqual(cliente["telefone"], "(11) 99999-8888")
        self.assertEqual(cliente["endereco_entrega"], "Rua A, 123 - Centro")
        self.assertTrue(cliente["perfil_completo"])

        loaded = self.client.get("/api/cliente/perfil").get_json()["cliente"]
        self.assertEqual(loaded["cpf_cnpj"], "12345678901")
        self.assertEqual(loaded["endereco_entrega"], "Rua A, 123 - Centro")

        relogin = self._google_login(email=email, sub=sub)
        self.assertEqual(relogin.status_code, 200)
        self.assertEqual(
            relogin.get_json()["cliente"]["telefone"], "(11) 99999-8888")

        with self.app.app_context():
            row = master_db().execute(
                "SELECT cpf_cnpj, telefone, endereco_entrega FROM clientes_pwa "
                "WHERE email=?",
                (email,),
            ).fetchone()
            self.assertEqual(row["cpf_cnpj"], "12345678901")
            self.assertEqual(row["endereco_entrega"], "Rua A, 123 - Centro")

    def test_customer_profile_rejects_invalid_or_duplicate_document(self):
        email, sub = "perfil.b@example.com", "google-sub-perfil-b"
        self.assertEqual(self._google_login(email=email, sub=sub).status_code, 200)

        invalid = self.client.put("/api/cliente/perfil", json={"cpf_cnpj": "123"})
        self.assertEqual(invalid.status_code, 400)

        self.master_change(
            "INSERT INTO clientes_pwa(nome,email,senha_hash,cpf_cnpj) "
            "VALUES(?,?,?,?)",
            ("Outro Cliente", "outro.perfil@example.com", "hash", "98765432100"),
        )
        duplicate = self.client.put(
            "/api/cliente/perfil", json={"cpf_cnpj": "987.654.321-00"})
        self.assertEqual(duplicate.status_code, 409)

    def test_customer_profile_requires_all_fields_for_completeness(self):
        email = "perfil.c@example.com"
        self.assertEqual(
            self._google_login(email=email, sub="google-sub-perfil-c").status_code,
            200,
        )
        sem_endereco = self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "12345678901",
            "telefone": "11999998888",
            "endereco_entrega": "",
        })
        self.assertEqual(sem_endereco.status_code, 200)
        self.assertFalse(sem_endereco.get_json()["cliente"]["perfil_completo"])

        sem_telefone = self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "12345678901",
            "telefone": "123",
            "endereco_entrega": "Rua A, 123",
        })
        self.assertEqual(sem_telefone.status_code, 200)
        self.assertFalse(sem_telefone.get_json()["cliente"]["perfil_completo"])

        completo = self.client.put("/api/cliente/perfil", json={
            "cpf_cnpj": "12345678901",
            "telefone": "11999998888",
            "endereco_entrega": "Rua A, 123",
        })
        self.assertTrue(completo.get_json()["cliente"]["perfil_completo"])

    def test_admin_sees_store_link_only_when_pwa_is_enabled(self):
        with self.app.app_context():
            create_admin(self.app, "Administrador", "master@example.com", PASSWORD)
        key = self._db_key(self.company)
        self.login("master@example.com")
        self.client.get("/admin/companies")

        page = self.client.get(f"/admin/companies/{self.company}/details")
        self.assertEqual(page.status_code, 200)
        self.assertNotIn(f"/pwa/loja/{key}", page.get_data(as_text=True))

        self.master_change(
            "UPDATE companies SET pwa_pedidos_ativo=1 WHERE id=?", (self.company,))
        page = self.client.get(f"/admin/companies/{self.company}/details")
        body = page.get_data(as_text=True)
        self.assertIn(f"/pwa/loja/{key}", body)
        self.assertIn("pwa_link.js", body)


if __name__ == "__main__":
    unittest.main()
