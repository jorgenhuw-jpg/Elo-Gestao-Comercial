"""Hosted checkout adapters and encrypted provider credentials."""
import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app

from .checkouts import CHECKOUT_TTL_MINUTES

PROVIDERS = {
    "MERCADO_PAGO": {"label": "Mercado Pago", "fields": ("access_token", "webhook_secret")},
    "PAGBANK": {"label": "PagBank", "fields": ("access_token", "webhook_token", "environment")},
    "ASAAS": {"label": "Asaas", "fields": ("api_key", "webhook_token", "environment")},
    "STRIPE": {"label": "Stripe", "fields": ("secret_key", "webhook_secret")},
    "PAGARME": {"label": "Pagar.me", "fields": ("secret_key", "environment")},
}


class GatewayError(ValueError):
    pass


def _configured_keys():
    """Chave primária seguida das chaves antigas aceitas para leitura/rotação."""
    primary = current_app.config.get("PAYMENT_ENCRYPTION_KEY", "")
    if not isinstance(primary, str) or not primary.strip():
        raise GatewayError("A chave PAYMENT_ENCRYPTION_KEY não está configurada no servidor.")
    keys = [primary.strip()]
    for name in ("PAYMENT_ENCRYPTION_KEYS_OLD", "PAYMENT_ENCRYPTION_KEY_PREVIOUS"):
        value = current_app.config.get(name, "")
        if isinstance(value, str):
            keys.extend(part for part in value.replace(",", " ").split() if part)
    unique = []
    for key in keys:
        if key not in unique:
            unique.append(key)
    return unique


def _fernet():
    key = _configured_keys()[0]
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise GatewayError("A chave de criptografia de pagamentos é inválida.") from exc


def _fernet_candidates():
    for key in _configured_keys():
        try:
            yield Fernet(key.encode("ascii"))
        except (ValueError, TypeError, UnicodeEncodeError) as exc:
            raise GatewayError("A chave de criptografia de pagamentos é inválida.") from exc


def key_fingerprint():
    """Identifica a chave primária sem expor o segredo (para log/CLI)."""
    key = current_app.config.get("PAYMENT_ENCRYPTION_KEY", "")
    if not isinstance(key, str) or not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def encrypt_credentials(credentials):
    return _fernet().encrypt(json.dumps(credentials, separators=(",", ":")).encode()).decode("ascii")


def decrypt_credentials(ciphertext):
    try:
        data = ciphertext.encode("ascii") if isinstance(ciphertext, str) else ciphertext
    except UnicodeEncodeError as exc:
        raise GatewayError("As credenciais armazenadas são inválidas.") from exc
    last_error = None
    for fernet in _fernet_candidates():
        try:
            credentials = json.loads(fernet.decrypt(data))
        except (InvalidToken, ValueError, TypeError, json.JSONDecodeError) as exc:
            last_error = exc
            continue
        if not isinstance(credentials, dict):
            raise GatewayError("As credenciais armazenadas são inválidas.")
        return credentials
    raise GatewayError("Não foi possível descriptografar as credenciais do gateway.") from last_error


def rotate_credentials(ciphertext):
    """Devolve (texto cifrado, alterado). Recriptografa com a chave primária."""
    primary = _fernet()
    try:
        data = ciphertext.encode("ascii") if isinstance(ciphertext, str) else ciphertext
        primary.decrypt(data)
        return ciphertext, False
    except (InvalidToken, UnicodeEncodeError, TypeError):
        pass
    credentials = decrypt_credentials(ciphertext)
    return encrypt_credentials(credentials), True


def rotate_all_credentials():
    """Recriptografa as credenciais de todas as empresas com a chave primária."""
    from ..db import _connect, master_db, tenant_path

    report = []
    companies = master_db().execute(
        "SELECT id,name,db_key FROM companies ORDER BY id"
    ).fetchall()
    for company in companies:
        conn = _connect(tenant_path(company["db_key"]))
        try:
            rotated = 0
            failed = []
            items = conn.execute(
                "SELECT provider,credentials_ciphertext FROM payment_provider_configs ORDER BY provider"
            ).fetchall()
            for item in items:
                try:
                    new_value, changed = rotate_credentials(item["credentials_ciphertext"])
                except GatewayError as exc:
                    failed.append((item["provider"], str(exc)))
                    continue
                if changed:
                    conn.execute(
                        "UPDATE payment_provider_configs SET credentials_ciphertext=?, "
                        "updated_at=CURRENT_TIMESTAMP WHERE provider=?",
                        (new_value, item["provider"]),
                    )
                    rotated += 1
            conn.commit()
            report.append({
                "company_id": company["id"],
                "company": company["name"],
                "rotated": rotated,
                "failed": failed,
            })
        finally:
            conn.close()
    return report


def _request_json(url, method="GET", token=None, payload=None, basic_user=None, headers=None, timeout=12):
    request_headers = {"Accept": "application/json", "User-Agent": "PliftSys/1.0"}
    body = None
    if payload is not None:
        request_headers["Content-Type"] = "application/json"
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if token:
        request_headers["Authorization"] = "Bearer " + token
    if basic_user:
        encoded = base64.b64encode((basic_user + ":").encode()).decode("ascii")
        request_headers["Authorization"] = "Basic " + encoded
    if headers:
        request_headers.update(headers)
    req = Request(url, data=body, headers=request_headers, method=method)
    try:
        with urlopen(req, timeout=timeout) as response:
            raw = response.read(1024 * 1024)
    except HTTPError as exc:
        raise GatewayError("O provedor recusou a solicitação de pagamento.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise GatewayError("Não foi possível conectar ao provedor de pagamentos.") from exc
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GatewayError("O provedor retornou uma resposta inválida.") from exc
    if not isinstance(data, dict):
        raise GatewayError("O provedor retornou uma resposta inválida.")
    return data


def _api_base(provider, credentials):
    environment = credentials.get("environment", "production")
    if environment not in {"production", "sandbox"}:
        raise GatewayError("Ambiente de gateway inválido.")
    sandbox = environment == "sandbox"
    return {
        "PAGBANK": "https://sandbox.api.pagseguro.com" if sandbox else "https://api.pagseguro.com",
        "ASAAS": "https://api-sandbox.asaas.com/v3" if sandbox else "https://api.asaas.com/v3",
        "PAGARME": "https://sdx-api.pagar.me/core/v5" if sandbox else "https://api.pagar.me/core/v5",
    }[provider]


def _method_type(method):
    if method == "PIX":
        return "pix"
    if method == "CREDITO":
        return "credit_card"
    raise GatewayError("O gateway online aceita somente Pix ou cartão de crédito à vista.")


def _money(cents_value):
    return f"{cents_value / 100:.2f}"


def create_checkout(provider, credentials, reference, amount_cents, method, description, webhook_url, return_url,
                    expires_in_minutes=CHECKOUT_TTL_MINUTES):
    if provider not in PROVIDERS:
        raise GatewayError("Provedor de pagamentos inválido.")
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        raise GatewayError("Valor de pagamento inválido.")
    if method not in {"PIX", "CREDITO"}:
        raise GatewayError("Escolha Pix ou cartão de crédito à vista para o checkout online.")
    if not isinstance(expires_in_minutes, int) or not 5 <= expires_in_minutes <= 1440:
        expires_in_minutes = CHECKOUT_TTL_MINUTES
    deadline = datetime.now(timezone.utc) + timedelta(minutes=expires_in_minutes)
    title = (description or "Venda Plift Sys")[:100]
    if provider == "MERCADO_PAGO":
        result = _request_json(
            "https://api.mercadopago.com/checkout/preferences", method="POST",
            token=credentials["access_token"], headers={"X-Idempotency-Key": reference},
            payload={
                "items": [{"title": title, "quantity": 1, "currency_id": "BRL", "unit_price": amount_cents / 100}],
                "external_reference": reference,
                "notification_url": webhook_url,
                "expires": True,
                "expiration_date_to": deadline.isoformat(timespec="seconds"),
                "back_urls": {"success": return_url, "pending": return_url, "failure": return_url},
                "payment_methods": {"installments": 1, "default_installments": 1,
                                    "excluded_payment_types": [
                                        {"id": value} for value in (
                                            ("credit_card", "debit_card", "ticket", "atm", "prepaid_card", "account_money")
                                            if method == "PIX" else
                                            ("bank_transfer", "debit_card", "ticket", "atm", "prepaid_card", "account_money")
                                        )
                                    ]},
            })
        return {"external_id": str(result.get("id", "")), "url": result.get("init_point", ""), "pix": ""}

    if provider == "PAGBANK":
        now = datetime.now(timezone.utc)
        result = _request_json(
            _api_base(provider, credentials) + "/checkouts", method="POST",
            token=credentials["access_token"], headers={"x-idempotency-key": reference},
            payload={
                "reference_id": reference,
                "expiration_date": deadline.isoformat(),
                "customer_modifiable": True,
                "items": [{"reference_id": reference, "name": title, "quantity": 1, "unit_amount": amount_cents}],
                "payment_methods": [{"type": "PIX" if method == "PIX" else "CREDIT_CARD"}],
                "payment_methods_configs": ([{"type": "CREDIT_CARD", "config_options": [
                    {"option": "INSTALLMENTS_LIMIT", "value": "1"}]}] if method == "CREDITO" else []),
                "payment_notification_urls": [webhook_url], "return_url": return_url,
            })
        links = result.get("links", [])
        checkout_url = next((link.get("href", "") for link in links if link.get("rel") == "PAY"), "")
        return {"external_id": str(result.get("id", "")), "url": checkout_url, "pix": ""}

    if provider == "ASAAS":
        base = _api_base(provider, credentials)
        customer = _request_json(base + "/customers", method="POST",
                     headers={"access_token": credentials["api_key"],
                          "Idempotency-Key": reference + "-customer"},
                                 payload={"name": title, "externalReference": reference})
        customer_id = customer.get("id")
        if not customer_id:
            raise GatewayError("O Asaas não criou o cadastro do pagador.")
        payment = _request_json(
            base + "/payments", method="POST",
            headers={"access_token": credentials["api_key"], "Idempotency-Key": reference},
            payload={"customer": customer_id, "billingType": "PIX" if method == "PIX" else "CREDIT_CARD",
                     "value": amount_cents / 100,
                     "dueDate": (datetime.now(timezone.utc) + timedelta(days=1)).date().isoformat(),
                     "description": title, "externalReference": reference,
                     "callback": {"successUrl": return_url, "autoRedirect": True}})
        return {"external_id": str(payment.get("id", "")), "url": payment.get("invoiceUrl", ""), "pix": ""}

    if provider == "STRIPE":
        form = {
            "mode": "payment", "success_url": return_url, "cancel_url": return_url,
            "client_reference_id": reference,
            "expires_at": str(int(deadline.timestamp()) + 60),
            "line_items[0][price_data][currency]": "brl",
            "line_items[0][price_data][product_data][name]": title,
            "line_items[0][price_data][unit_amount]": str(amount_cents),
            "line_items[0][quantity]": "1",
            "metadata[external_reference]": reference,
            "payment_method_types[0]": "pix" if method == "PIX" else "card",
        }
        body = urlencode(form).encode("ascii")
        req = Request("https://api.stripe.com/v1/checkout/sessions", data=body,
                      headers={"Authorization": "Bearer " + credentials["secret_key"],
                               "Content-Type": "application/x-www-form-urlencoded",
                               "Idempotency-Key": reference}, method="POST")
        try:
            with urlopen(req, timeout=12) as response:
                result = json.loads(response.read(1024 * 1024).decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GatewayError("Não foi possível criar o checkout Stripe.") from exc
        return {"external_id": str(result.get("id", "")), "url": result.get("url", ""), "pix": ""}

    if provider == "PAGARME":
        accepted = "pix" if method == "PIX" else "credit_card"
        settings = {"accepted_payment_methods": [accepted]}
        if method == "CREDITO":
            settings["credit_card_settings"] = {
                "operation_type": "auth_and_capture",
                "installments_setup": {"max_installments": 1, "amount": amount_cents,
                                       "customer_fee": False, "free_installments": 1},
            }
        if method == "PIX":
            settings["pix_settings"] = {"expires_in": 3600}
        result = _request_json(
            _api_base(provider, credentials) + "/paymentlinks", method="POST",
            basic_user=credentials["secret_key"], headers={"Idempotency-Key": reference},
            payload={"type": "order", "name": (title[:48] + " " + reference[-12:])[:64], "max_paid_sessions": 1,
                     "expires_in": expires_in_minutes,
                     "payment_settings": settings,
                     "cart_settings": {"items": [{"name": title, "description": "reference:" + reference,
                                                    "amount": amount_cents,
                                                    "default_quantity": 1}]}})
        return {"external_id": str(result.get("id", "")), "url": result.get("url", ""), "pix": ""}

    raise GatewayError("Provedor de pagamentos não suportado.")


def verify_webhook(provider, credentials, raw_body, headers, query):
    if provider == "PAGBANK":
        signature = headers.get("x-authenticity-token", "")
        expected = hashlib.sha256((credentials["webhook_token"] + "-").encode() + raw_body).hexdigest()
        return bool(signature) and hmac.compare_digest(signature.lower(), expected)
    if provider == "ASAAS":
        supplied = headers.get("asaas-access-token", "")
        expected = credentials["webhook_token"]
        return bool(supplied) and hmac.compare_digest(supplied, expected)
    if provider == "STRIPE":
        pieces = {}
        for pair in headers.get("stripe-signature", "").split(","):
            key, separator, value = pair.partition("=")
            if separator:
                pieces.setdefault(key, []).append(value)
        try:
            timestamp = int(pieces["t"][0])
        except (KeyError, ValueError, IndexError):
            return False
        if abs(time.time() - timestamp) > 300:
            return False
        signed = str(timestamp).encode() + b"." + raw_body
        expected = hmac.new(credentials["webhook_secret"].encode(), signed, hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(signature, expected) for signature in pieces.get("v1", []))
    if provider == "MERCADO_PAGO":
        signature = headers.get("x-signature", "")
        request_id = headers.get("x-request-id", "")
        data_id = query.get("data.id", query.get("id", "")).lower()
        parts = {}
        for pair in signature.split(","):
            key, separator, value = pair.strip().partition("=")
            if separator:
                parts[key] = value
        timestamp, supplied = parts.get("ts"), parts.get("v1")
        if not timestamp or not supplied or not data_id or not request_id:
            return False
        manifest = f"id:{data_id};request-id:{request_id};ts:{timestamp};"
        expected = hmac.new(credentials["webhook_secret"].encode(), manifest.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(supplied, expected)
    if provider == "PAGARME":
        # Pagar.me does not document a signed webhook header for this flow; the
        # callback is only a hint and fetch_payment must verify it server-to-server.
        return True
    return False


def fetch_payment(provider, credentials, external_id):
    if provider == "MERCADO_PAGO":
        data = _request_json("https://api.mercadopago.com/v1/payments/" + external_id,
                             token=credentials["access_token"])
        return {"status": data.get("status"), "amount_cents": round(float(data.get("transaction_amount", 0)) * 100),
                "reference": data.get("external_reference"), "id": data.get("id")}
    if provider == "PAGBANK":
        data = _request_json(_api_base(provider, credentials) + "/charges/" + external_id,
                             token=credentials["access_token"])
        amount = data.get("amount", {}).get("value", 0)
        return {"status": data.get("status"), "amount_cents": int(amount),
                "reference": data.get("reference_id"), "id": data.get("id")}
    if provider == "ASAAS":
        data = _request_json(_api_base(provider, credentials) + "/payments/" + external_id,
                             headers={"access_token": credentials["api_key"]})
        return {"status": data.get("status"), "amount_cents": round(float(data.get("value", 0)) * 100),
                "reference": data.get("externalReference"), "id": data.get("id")}
    if provider == "STRIPE":
        data = _request_json("https://api.stripe.com/v1/checkout/sessions/" + external_id,
                             token=credentials["secret_key"])
        return {"status": data.get("payment_status"), "amount_cents": int(data.get("amount_total", 0)),
                "reference": data.get("client_reference_id") or data.get("metadata", {}).get("external_reference"),
                "id": data.get("id")}
    if provider == "PAGARME":
        data = _request_json(_api_base(provider, credentials) + "/orders/" + external_id,
                             basic_user=credentials["secret_key"])
        charges = data.get("charges", [])
        charge = charges[0] if charges else {}
        amount = charge.get("amount", {}).get("paid") or charge.get("amount", {}).get("value") or 0
        reference = data.get("code") or data.get("metadata", {}).get("external_reference")
        if not reference:
            for item in data.get("items", []):
                description = item.get("description", "")
                if isinstance(description, str) and description.startswith("reference:"):
                    reference = description[len("reference:"):]
                    break
        return {"status": charge.get("status", data.get("status")), "amount_cents": int(amount),
                "reference": reference,
                "id": charge.get("id", data.get("id"))}
    raise GatewayError("Provedor de pagamentos não suportado.")


def is_approved(provider, status):
    if provider == "MERCADO_PAGO":
        return status == "approved"
    if provider == "PAGBANK":
        return status == "PAID"
    if provider == "ASAAS":
        return status in {"CONFIRMED", "RECEIVED"}
    if provider == "STRIPE":
        return status == "paid"
    if provider == "PAGARME":
        return status in {"paid", "succeeded"}
    return False


def is_rejected(provider, status):
    if provider == "MERCADO_PAGO":
        return status in {"rejected", "cancelled", "refunded", "charged_back"}
    if provider == "PAGBANK":
        return status in {"DECLINED", "CANCELED", "CANCELLED"}
    if provider == "ASAAS":
        return status in {"REFUSED", "CANCELLED", "DELETED", "OVERDUE", "REFUNDED"}
    if provider == "STRIPE":
        return status in {"unpaid", "canceled"}
    if provider == "PAGARME":
        return status in {"failed", "canceled", "cancelled"}
    return False
