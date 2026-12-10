"""Validação e normalização do cadastro de clientes."""
import re

PERSON_TYPES = ("PF", "PJ")

STATES = frozenset({
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
})

_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_CONTROL_NOTES = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SPACES = re.compile(r"\s+")


def only_digits(value):
    return re.sub(r"[^0-9]", "", str(value or ""))


def format_document(value):
    digits = only_digits(value)
    if len(digits) == 11:
        return f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}"
    if len(digits) == 14:
        return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"
    return str(value or "").strip()


def normalize_document(value):
    """Grava CPF/CNPJ sem pontuação e preserva outros formatos livres."""
    digits = only_digits(value)
    if len(digits) in (11, 14):
        return digits
    return str(value or "").strip()


def format_zip(value):
    digits = only_digits(value)
    if len(digits) == 8:
        return f"{digits[:5]}-{digits[5:]}"
    return str(value or "").strip()


def format_phone(value):
    digits = only_digits(value)
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) == 11:
        return f"({digits[:2]}) {digits[2:7]}-{digits[7:]}"
    if len(digits) == 10:
        return f"({digits[:2]}) {digits[2:6]}-{digits[6:]}"
    return str(value or "").strip()


def valid_cpf(digits):
    if len(digits) != 11 or len(set(digits)) == 1:
        return False
    for size in (9, 10):
        total = sum(int(digit) * weight for digit, weight in zip(digits[:size], range(size + 1, 1, -1)))
        check = (total * 10) % 11
        if check == 10:
            check = 0
        if check != int(digits[size]):
            return False
    return True


def valid_cnpj(digits):
    if len(digits) != 14 or len(set(digits)) == 1:
        return False
    weights = [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2]
    for size in (12, 13):
        total = sum(int(digit) * weight for digit, weight in zip(digits[:size], weights[-size:]))
        check = 11 - total % 11
        if check >= 10:
            check = 0
        if check != int(digits[size]):
            return False
    return True


def _text(value, label, limit, required=False):
    text = _SPACES.sub(" ", _CONTROL.sub(" ", str(value or ""))).strip()
    if required and not text:
        raise ValueError(f"Informe {label}.")
    if len(text) > limit:
        raise ValueError(f"{label} deve ter no máximo {limit} caracteres.")
    return text


def _notes(value):
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL_NOTES.sub("", text)
    text = "\n".join(line.rstrip() for line in text.split("\n")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > 1000:
        raise ValueError("Observações devem ter no máximo 1000 caracteres.")
    return text


def _email(value):
    text = _text(value, "e-mail", 150)
    if text and not _EMAIL.fullmatch(text):
        raise ValueError("Informe um e-mail válido.")
    return text.lower()


def _phone(value):
    digits = only_digits(value)
    if not digits:
        return ""
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) not in (10, 11):
        raise ValueError("Informe o telefone com DDD.")
    return format_phone(digits)


def _document(person_type, value):
    digits = only_digits(value)
    if person_type == "PF":
        if not digits:
            raise ValueError("Informe o CPF.")
        if not valid_cpf(digits):
            raise ValueError("Informe um CPF válido.")
    else:
        if not digits:
            raise ValueError("Informe o CNPJ.")
        if not valid_cnpj(digits):
            raise ValueError("Informe um CNPJ válido.")
    return digits


def _state(value, suffix):
    state = _text(value, f"UF{suffix}", 2).upper()
    if not state:
        raise ValueError(f"Informe a UF{suffix}.")
    if state not in STATES:
        raise ValueError(f"UF{suffix} inválida.")
    return state


def _zip(value, suffix):
    digits = only_digits(value)
    if not digits:
        raise ValueError(f"Informe o CEP{suffix}.")
    if len(digits) != 8:
        raise ValueError(f"Informe um CEP válido{suffix}.")
    return format_zip(digits)


def _address(form, prefix=""):
    suffix = " de entrega" if prefix else ""
    return {
        prefix + "zip": _zip(form.get(prefix + "zip"), suffix),
        prefix + "street": _text(
            form.get(prefix + "street"), f"logradouro{suffix}", 160, required=True
        ),
        prefix + "number": _text(
            form.get(prefix + "number"), f"número{suffix}", 20, required=True
        ),
        prefix + "complement": _text(
            form.get(prefix + "complement"), f"complemento{suffix}", 80
        ),
        prefix + "district": _text(
            form.get(prefix + "district"), f"bairro{suffix}", 80, required=True
        ),
        prefix + "city": _text(
            form.get(prefix + "city"), f"cidade{suffix}", 100, required=True
        ),
        prefix + "state": _state(form.get(prefix + "state"), suffix),
    }


def save_client(db, form):
    """Valida o formulário, grava o cliente e retorna o id."""
    raw_id = str(form.get("id", "")).strip()
    if raw_id and not (raw_id.isdigit() and len(raw_id) <= 10):
        raise ValueError("Cadastro de cliente inválido.")
    client_id = int(raw_id) if raw_id else None

    person_type = str(form.get("person_type", "")).strip().upper()
    if person_type not in PERSON_TYPES:
        raise ValueError("Selecione pessoa física ou jurídica.")
    name = _text(form.get("name"), "nome", 160, required=True)
    trade_name = "" if person_type == "PF" else _text(
        form.get("trade_name"), "nome fantasia", 120
    )

    data = {
        "person_type": person_type,
        "name": name,
        "trade_name": trade_name,
        "document": _document(person_type, form.get("document")),
        "phone": _phone(form.get("phone")),
        "email": _email(form.get("email")),
    }
    data.update(_address(form))

    same = str(form.get("delivery_same", "")).strip().lower() in {"1", "on", "true", "yes"}
    if same:
        data.update({
            "delivery_same": 1,
            "delivery_zip": "",
            "delivery_street": "",
            "delivery_number": "",
            "delivery_complement": "",
            "delivery_district": "",
            "delivery_city": "",
            "delivery_state": "",
        })
    else:
        data["delivery_same"] = 0
        data.update(_address(form, "delivery_"))

    data["notes"] = _notes(form.get("notes"))
    data["marketing_consent"] = 1 if str(
        form.get("marketing_consent", "")
    ).strip().lower() in {"1", "on", "true", "yes"} else 0

    duplicate = db.execute(
        "SELECT id FROM clients WHERE document=? AND id<>?",
        (data["document"], client_id or 0),
    ).fetchone()
    if duplicate:
        raise ValueError("Já existe um cliente cadastrado com este CPF/CNPJ.")

    if client_id:
        if not db.execute("SELECT id FROM clients WHERE id=?", (client_id,)).fetchone():
            raise ValueError("Cliente não encontrado.")
        assignments = ", ".join(f"{column}=?" for column in data)
        db.execute(
            f"UPDATE clients SET {assignments}, updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (*data.values(), client_id),
        )
        return client_id

    columns = ", ".join(data)
    placeholders = ", ".join("?" for _ in data)
    cursor = db.execute(
        f"INSERT INTO clients({columns}, updated_at) "
        f"VALUES({placeholders}, CURRENT_TIMESTAMP)",
        tuple(data.values()),
    )
    return cursor.lastrowid
