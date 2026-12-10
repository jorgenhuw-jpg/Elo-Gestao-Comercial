"""Consulta de CEP com ViaCEP e fallback para BrasilAPI."""
import json
import re
import urllib.request

from .clients import STATES, format_zip, only_digits

TIMEOUT_SECONDS = 4
MAX_RESPONSE_BYTES = 64 * 1024
USER_AGENT = "PliftSys/1.0 (+https://pliftsys.muancient.net)"
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


class CepError(Exception):
    status = 502


class CepInvalid(CepError):
    status = 400


class CepNotFound(CepError):
    status = 404


class CepUnavailable(CepError):
    status = 502


def normalize_cep(value):
    digits = only_digits(value)
    if len(digits) != 8:
        raise CepInvalid("Informe um CEP com 8 dígitos.")
    return digits


def _text(value, limit):
    text = _SPACES.sub(" ", _CONTROL.sub(" ", str(value or ""))).strip()
    return text[:limit]


def _state(value):
    state = _text(value, 2).upper()
    return state if state in STATES else ""


def _address(zip_code, street, district, city, state):
    return {
        "zip": format_zip(zip_code),
        "street": _text(street, 160),
        "district": _text(district, 80),
        "city": _text(city, 100),
        "state": _state(state),
    }


def _request_json(url):
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Resposta de CEP muito grande.")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Resposta de CEP inválida.")
    return data


def _viacep(cep):
    data = _request_json(f"https://viacep.com.br/ws/{cep}/json/")
    if data.get("erro"):
        raise CepNotFound("CEP não encontrado.")
    return _address(cep, data.get("logradouro"), data.get("bairro"),
                    data.get("localidade"), data.get("uf"))


def _brasilapi(cep):
    data = _request_json(f"https://brasilapi.com.br/api/cep/v1/{cep}")
    return _address(cep, data.get("street"), data.get("neighborhood"),
                    data.get("city"), data.get("state"))


def lookup_cep(value):
    """Retorna apenas logradouro, bairro, cidade e UF (nunca número/complemento)."""
    cep = normalize_cep(value)
    not_found = False
    for provider in (_viacep, _brasilapi):
        try:
            return provider(cep)
        except CepNotFound:
            not_found = True
        except Exception:
            # Serviço indisponível ou resposta inválida: tenta o próximo.
            continue
    if not_found:
        raise CepNotFound("CEP não encontrado. Preencha o endereço manualmente.")
    raise CepUnavailable(
        "Serviço de CEP indisponível. Preencha o endereço manualmente."
    )
