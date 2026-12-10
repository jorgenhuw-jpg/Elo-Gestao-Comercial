"""Dados impressos nos comprovantes: loja, vendedor, cliente e entrega."""
from ..db import master_db
from .clients import format_document, format_phone, format_zip, only_digits


def address_lines(data, prefix=""):
    """Monta as linhas de endereço ignorando os campos que não foram preenchidos."""
    street = str(data.get(prefix + "street") or "").strip()
    number = str(data.get(prefix + "number") or "").strip()
    complement = str(data.get(prefix + "complement") or "").strip()
    district = str(data.get(prefix + "district") or "").strip()
    city = str(data.get(prefix + "city") or "").strip()
    state = str(data.get(prefix + "state") or "").strip()
    zip_code = str(data.get(prefix + "zip") or "").strip()

    lines = []
    first = street
    if number:
        first = f"{first}, {number}" if first else number
    if complement:
        first = f"{first} - {complement}" if first else complement
    if first:
        lines.append(first)

    region = " - ".join(part for part in (district, city) if part)
    if state:
        region = f"{region}/{state}" if region else state
    if region:
        lines.append(region)
    if zip_code:
        lines.append("CEP " + format_zip(zip_code))
    return lines


def company_profile(company_id):
    item = master_db().execute(
        "SELECT name,document,phone,zip,street,number,complement,district,city,state "
        "FROM companies WHERE id=?",
        (company_id,),
    ).fetchone()
    if not item:
        return {"name": "", "document": "", "document_label": "CNPJ/CPF",
                "phone": "", "address": []}
    data = dict(item)
    digits = only_digits(data["document"])
    label = "CNPJ" if len(digits) == 14 else "CPF" if len(digits) == 11 else "CNPJ/CPF"
    return {
        "name": data["name"],
        "document": format_document(data["document"]),
        "document_label": label,
        "phone": format_phone(data["phone"]),
        "address": address_lines(data),
    }


def client_profile(client):
    if not client:
        return None
    data = dict(client) if not isinstance(client, dict) else client
    same = bool(data.get("delivery_same", 1))
    return {
        "name": data.get("name", ""),
        "trade_name": data.get("trade_name", ""),
        "document": format_document(data.get("document")),
        "phone": format_phone(data.get("phone")),
        "email": data.get("email", ""),
        "address": address_lines(data),
        "delivery_same": same,
        "delivery": address_lines(data) if same else address_lines(data, "delivery_"),
    }


def seller_names(user_ids):
    ids = sorted({int(item) for item in user_ids if item})
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    result = master_db().execute(
        f"SELECT id,name FROM users WHERE id IN ({marks})", ids
    ).fetchall()
    return {item["id"]: item["name"] for item in result}


def seller_name(user_id):
    return seller_names([user_id]).get(user_id, "")
