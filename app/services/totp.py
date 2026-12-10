"""Segundo fator TOTP (RFC 6238) usando apenas a biblioteca padrão.

Implementado localmente para manter o projeto sem dependências extras além de
Flask/Werkzeug/Jinja2. Compatível com Google Authenticator, Authy, 1Password,
Microsoft Authenticator e afins (SHA-1, 6 dígitos, janela de 30 segundos).

A única exceção é o desenho do QR Code de configuração, que usa a biblioteca
`qrcode` (Python puro), em `provisioning_qr_svg`.
"""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

import qrcode
import qrcode.image.svg

DIGITS = 6
STEP_SECONDS = 30
WINDOW_STEPS = 1
SECRET_BYTES = 20
MIN_SECRET_BYTES = 10


def new_secret():
    """Gera um segredo aleatório em Base32 (formato aceito por autenticadores)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def _key(secret):
    if not isinstance(secret, str):
        raise ValueError("Segredo inválido.")
    cleaned = secret.strip().replace(" ", "").upper()
    if not cleaned or len(cleaned) > 128:
        raise ValueError("Segredo inválido.")
    try:
        raw = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8), casefold=True)
    except Exception as error:
        raise ValueError("Segredo inválido.") from error
    if len(raw) < MIN_SECRET_BYTES:
        raise ValueError("Segredo inválido.")
    return raw


def _hotp(raw_key, counter):
    digest = hmac.new(raw_key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    truncated = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return truncated % (10 ** DIGITS)


def code_at(secret, timestamp=None):
    raw = _key(secret)
    moment = time.time() if timestamp is None else timestamp
    return f"{_hotp(raw, int(moment // STEP_SECONDS)):0{DIGITS}d}"


def verify(secret, code, timestamp=None, window=WINDOW_STEPS):
    """Valida o código aceitando uma janela de tolerância para relógios defasados."""
    if not isinstance(code, str):
        return False
    candidate = "".join(code.split())
    if len(candidate) != DIGITS or not candidate.isdigit():
        return False
    try:
        raw = _key(secret)
    except ValueError:
        return False
    moment = time.time() if timestamp is None else timestamp
    current = int(moment // STEP_SECONDS)
    valid = False
    for offset in range(-window, window + 1):
        expected = f"{_hotp(raw, current + offset):0{DIGITS}d}"
        valid = hmac.compare_digest(expected, candidate) or valid
    return valid


def provisioning_uri(secret, email, issuer="Plift Sys"):
    label = quote(f"{issuer}:{email}", safe="")
    params = urlencode({
        "secret": secret,
        "issuer": issuer,
        "algorithm": "SHA1",
        "digits": DIGITS,
        "period": STEP_SECONDS,
    })
    return f"otpauth://totp/{label}?{params}"


def provisioning_qr_svg(secret, email, issuer="Plift Sys"):
    """Desenha o URI de configuração como QR Code em SVG, gerado no servidor.

    Devolve o SVG como texto para ser embutido direto no HTML. Assim não é
    preciso carregar script de CDN nem usar `data:` (que a CSP restringiria), e
    o segredo nunca sai do servidor.
    """
    image = qrcode.make(
        provisioning_uri(secret, email, issuer),
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=10,
        border=2,
    )
    return image.to_string().decode("utf-8")
