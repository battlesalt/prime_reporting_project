"""Текст ежедневной сводки. Короткие строки — чтобы читалось с телефона."""

from datetime import timedelta

from prime.baseline import day_type
from prime.context import Context


def rub(x: float) -> str:
    return f"{x:,.0f} ₽".replace(",", " ")


def num(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def pct(x: float) -> str:
    return f"{x:.1%}".replace(".", ",")


def delta(cur, prev) -> str:
    if cur is None or not prev:
        return ""
    change = cur / prev - 1
    arrow = "▲" if change > 0 else "▼" if change < 0 else "="
    return f" {arrow}{abs(change):.1%}".replace(".", ",")


def _v(m: dict, name: str, fmt) -> str:
    item = m[name]
    if item["value"] is None or (item["value"] == 0 and not item["reliable"]):
        return "нет данных"
    text = fmt(item["value"])
    return text if item["reliable"] else text + " ⚠️"


def format_report(ctx: Context, m: dict, checks: list[dict], factors: dict, alerts: list[dict],
                  notes: list[str] | None = None) -> str:
    day = ctx.day
    kinds = {"working": "рабочий день", "weekend": "выходной", "holiday": "праздник"}
    lines = [
        f"📊 ПРАЙМ · отчёт на {ctx.report_date:%d.%m.%Y}",
        f"Данные за {day:%d.%m.%Y} ({kinds[day_type(day, ctx.nonworking)]}), пояс {ctx.settings.timezone}",
        "",
        "Выручка",
        f"  за день: {_v(m, 'revenue_day', rub)}",
        f"  за 7 дней: {_v(m, 'revenue_7d', rub)}{delta(m['revenue_7d']['value'], m['revenue_prev_7d']['value'])}",
        f"  средний платёж: {_v(m, 'avg_payment_day', rub)}",
        f"  неуспешных платежей: {_v(m, 'failed_share_day', pct)}",
        "",
        "Подписки",
        f"  активных: {_v(m, 'active_subs', num)}",
        f"  новых за 7 дней: {_v(m, 'new_subs_7d', num)}{delta(m['new_subs_7d']['value'], m['new_subs_prev_7d']['value'])}",
        f"  отмен за 7 дней: {_v(m, 'cancellations_7d', num)}"
        f"{delta(m['cancellations_7d']['value'], m['cancellations_prev_7d']['value'])}",
        f"  отток за 7 дней: {_v(m, 'churn_7d', pct)}",
    ]
    if m["expensive_share_7d"]["value"] is not None:
        lines.append(f"  из отмен «дорого»: {_v(m, 'expensive_share_7d', pct)}")
    if m["dau_day"]["value"] is not None:
        lines += ["", "Активность",
                  f"  DAU: {_v(m, 'dau_day', num)}",
                  f"  DAU/MAU: {_v(m, 'stickiness', pct)}"]

    if factors:
        lines += ["", "Почему изменилась выручка (7 дн. к пред. 7 дн.)",
                  f"  подписки: {factors['active']:+,.0f} ₽".replace(",", " "),
                  f"  платежей на подписку: {factors['frequency']:+,.0f} ₽".replace(",", " "),
                  f"  средний платёж: {factors['price']:+,.0f} ₽".replace(",", " ")]
    else:
        lines += ["", "Почему изменилась выручка",
                  "  не рассчитано: за последние две недели есть дни с неполными данными"]

    usd, usd_week = ctx.fx.get((day, "USD")), ctx.fx.get((day - timedelta(days=7), "USD"))
    lines += ["", "Внешний фон"]
    if usd:
        lines.append(f"  USD ЦБ: {usd[1]:.2f} ₽{delta(usd[1], usd_week[1] if usd_week else None)} за неделю"
                     .replace(".", ",", 1))
    else:
        lines.append("  курсы ЦБ получить не удалось")
    sber = (ctx.sber or {}).get("data")
    if sber:
        months = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
        month = sber["month"]
        lines.append(f"  Реальные расходы населения, СберИндекс ({months[month.month - 1]} {month.year}, дек 2018 = 100):")
        for category, (value, mom, yoy) in sber["values"].items():
            parts = [f"{value:.1f}".replace(".", ",")]
            if mom is not None:
                parts.append("за месяц " + f"{mom:+.1%}".replace(".", ","))
            if yoy is not None:
                parts.append("за год " + f"{yoy:+.1%}".replace(".", ","))
            lines.append(f"    {category.lower()}: " + ", ".join(parts))
    elif (ctx.sber or {}).get("status") not in (None, "off"):
        lines.append("  данные СберИндекса получить не удалось")
    if ctx.calendar_source != "api":
        lines.append("  календарь недоступен: праздники не учтены")

    bad = [c for c in checks if c["status"] in ("fail", "warn")]
    lines += ["", f"Проверки данных: {len(checks) - len(bad)} из {len(checks)} в порядке"]
    lines += [f"  {'❌' if c['status'] == 'fail' else '⚠️'} {c['detail']}" for c in bad]
    warnings = [a for a in alerts if a["kind"] != "info"]
    if warnings:
        lines.append(f"Предупреждений: {len(warnings)}")
    elif notes:
        lines.append("Новых предупреждений нет")
    else:
        lines.append("Предупреждений нет")
    lines += [f"  • {note}" for note in notes or []]
    if any(not item["reliable"] and item["value"] is not None for item in m.values()):
        lines.append("⚠️ — метрика посчитана по неполным данным")
    return "\n".join(lines)
