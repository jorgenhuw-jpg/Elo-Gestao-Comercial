"""Validação dos dados comerciais da loja impressos no comprovante."""
import re

from .clients import (
    STATES, format_phone, format_zip, only_digits, valid_cnpj, valid_cpf,
)

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


def _text(value, label, limit, required=False):
    text = _SPACES.sub(" ", _CONTROL.sub(" ", str(value or ""))).strip()
    if required and not text:
        raise ValueError(f"Informe {label}.")
    if len(text) > limit:
        raise ValueError(f"{label} deve ter no máximo {limit} caracteres.")
    return text


def _document(value):
    digits = only_digits(value)
    if not digits:
        return ""
    if len(digits) == 11 and valid_cpf(digits):
        return digits
    if len(digits) == 14 and valid_cnpj(digits):
        return digits
    raise ValueError("Informe um CPF ou CNPJ válido.")


def _phone(value):
    digits = only_digits(value)
    if not digits:
        return ""
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) not in (10, 11):
        raise ValueError("Informe o telefone da loja com DDD.")
    return format_phone(digits)


def save_company_details(db, company_id, form):
    """Grava os dados da loja no banco master; endereço é opcional, mas completo."""
    data = {
        "document": _document(form.get("document")),
        "phone": _phone(form.get("phone")),
        "zip": _text(form.get("zip"), "CEP", 9),
        "street": _text(form.get("street"), "logradouro", 160),
        "number": _text(form.get("number"), "número", 20),
        "complement": _text(form.get("complement"), "complemento", 80),
        "district": _text(form.get("district"), "bairro", 80),
        "city": _text(form.get("city"), "cidade", 100),
        "state": _text(form.get("state"), "UF", 2).upper(),
    }
    address = ("zip", "street", "number", "district", "city", "state")
    if any(data[field] for field in address):
        missing = [field for field in address if not data[field]]
        if missing:
            raise ValueError(
                "Para imprimir o endereço da loja, preencha CEP, logradouro, "
                "número, bairro, cidade e UF."
            )
        digits = only_digits(data["zip"])
        if len(digits) != 8:
            raise ValueError("Informe um CEP válido para a loja.")
        data["zip"] = format_zip(digits)
        if data["state"] not in STATES:
            raise ValueError("UF da loja inválida.")
    else:
        data.update({"zip": "", "street": "", "number": "", "complement": "",
                     "district": "", "city": "", "state": ""})

    assignments = ", ".join(f"{column}=?" for column in data)
    cursor = db.execute(
        f"UPDATE companies SET {assignments} WHERE id=?",
        (*data.values(), company_id),
    )
    if cursor.rowcount != 1:
        raise ValueError("Empresa não encontrada.")
    return data
