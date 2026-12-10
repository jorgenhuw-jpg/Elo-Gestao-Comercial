from datetime import date, datetime, timedelta
from flask import Blueprint, render_template, session
from .db import DEFAULT_ANNUAL_LIMIT_CENTS
from .security import require_login, roles_required
from .services.common import company_required, rows, row
from .services.money import fmt

main_bp = Blueprint("main", __name__)

@main_bp.get("/dashboard")
@require_login
@roles_required("ADMIN", "LOJA")
@company_required
def dashboard():
    today = date.today()
    hour = datetime.now().hour
    greeting = "Bom dia" if 5 <= hour < 12 else "Boa tarde" if 12 <= hour < 18 else "Boa noite"
    sales = row("SELECT COALESCE(SUM(total_cents),0) AS total, COUNT(*) AS count FROM sales WHERE status='COMPLETED' AND date(created_at)=date('now','localtime')")
    month = row("SELECT COALESCE(SUM(total_cents),0) AS total FROM sales WHERE status='COMPLETED' AND strftime('%Y-%m',created_at)=strftime('%Y-%m','now','localtime')")
    outflow = row("SELECT COALESCE(SUM(amount_cents),0) AS total FROM financial_entries WHERE kind='SAIDA' AND date(paid_at)=date('now','localtime')")
    low = rows("SELECT id,name,sku,stock,min_stock FROM products WHERE active=1 AND stock<=min_stock ORDER BY stock LIMIT 8")
    popular = rows("SELECT product_name AS name, SUM(qty) AS quantity FROM sale_items JOIN sales ON sales.id=sale_items.sale_id WHERE sales.status='COMPLETED' AND strftime('%Y-%m',sales.created_at)=strftime('%Y-%m','now','localtime') GROUP BY product_id,product_name ORDER BY quantity DESC LIMIT 5")
    limit = session.get("company", {}).get("annual_limit_cents", DEFAULT_ANNUAL_LIMIT_CENTS)
    annual = row("SELECT COALESCE(SUM(total_cents),0) AS total FROM sales WHERE status='COMPLETED' AND strftime('%Y',created_at)=strftime('%Y','now','localtime')")
    weekly_rows = rows("SELECT date(created_at,'localtime') AS day, COALESCE(SUM(total_cents),0) AS total FROM sales WHERE status='COMPLETED' AND date(created_at,'localtime') >= date('now','localtime','-6 days') GROUP BY date(created_at,'localtime') ORDER BY day")
    weekly_totals = {entry["day"]: entry["total"] for entry in weekly_rows}
    chart_days = [(today - timedelta(days=offset)) for offset in range(6, -1, -1)]
    ceiling = max([entry["total"] for entry in weekly_rows] or [1])
    weekdays = ("SEG", "TER", "QUA", "QUI", "SEX", "SÁB", "DOM")
    week = [{"day": d.strftime("%d"), "weekday": weekdays[d.weekday()],
             "label": d.strftime("%d/%m/%Y"), "total": weekly_totals.get(d.isoformat(), 0),
             "height": max(4, round(weekly_totals.get(d.isoformat(), 0) * 100 / ceiling)) if ceiling else 4,
             "today": d == today} for d in chart_days]
    month_names = ("janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro")
    return render_template("dashboard.html", sales=sales, month=month, outflow=outflow,
        low=low, popular=popular, limit=limit, annual=annual, fmt=fmt,
        today_label=f"{today.day:02d} {month_names[today.month-1].upper()} {today.year}",
        greeting=greeting, month_label=month_names[today.month-1].upper(), year=today.year,
        week=week, week_total=sum(day["total"] for day in week))
