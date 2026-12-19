"""Текст ежедневной сводки. Короткие строки — чтобы читалось с телефона."""

from datetime import timedelta
from html import escape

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


# --- Шапка для руководителя: вердикт, главные числа, «Что делать», детали под спойлером ------
#
# Сводка состоит из двух частей:
#   шапка — читается за 10 секунд: всё ли в порядке и что делать;
#   детали — прежний полный отчёт (format_report) в сворачиваемой цитате Telegram.
# Вердикт не придумывает ничего сверх того, что уже решили проверки и правила алёртов:
#   🔴 — открыт бизнес-инцидент (новый или продолжается);
#   🟡 — не прошла хотя бы одна проверка качества данных;
#   🟢 — ни того, ни другого.
# «Что делать» при инциденте — подсказка правила (hint в anomalies.py), при проблеме с данными —
# [summary] data_action в config.toml. Если инцидентов и проблем нет — «действий не требуется».

WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
TG_LIMIT = 4096


def short(x: float) -> str:
    """14 587 481 -> «14,6 млн», 194 513 -> «194,5 тыс.», 732 -> «732»."""
    for size, word in ((1e9, "млрд"), (1e6, "млн"), (1e3, "тыс.")):
        if abs(x) >= size:
            return f"{x / size:.1f}".replace(".", ",") + f" {word}"
    return f"{x:.0f}"


def change(cur, prev) -> str:
    """«+2,1%» к прошлой неделе или пусто, если сравнить не с чем."""
    if cur is None or not prev:
        return ""
    return f"{cur / prev - 1:+.1%}".replace(".", ",").replace("-", "−")


def _key(m: dict, name: str, fmt) -> str:
    item = m[name]
    if item["value"] is None or (item["value"] == 0 and not item["reliable"]):
        return "нет данных"
    return fmt(item["value"]) + ("" if item["reliable"] else " ⚠️")


def is_external(check: dict) -> bool:
    """Внешний источник (курс ЦБ, календарь, СберИндекс): его сбой не делает наши метрики недостоверными."""
    return check["name"].startswith("external_")


def verdict(incidents: list[dict], checks: list[dict]) -> tuple[str, str]:
    """(значок, заголовок) по уже принятым решениям проверок и правил."""
    if any(i["new"] for i in incidents):
        return "🔴", "нужно внимание"
    if incidents:
        return "🔴", "инцидент продолжается"
    if any(c["status"] in ("fail", "warn") and not is_external(c) for c in checks):
        return "🟡", "данные неполные"
    return "🟢", "всё в норме"


def summary_lines(ctx: Context, m: dict, checks: list[dict], incidents: list[dict]) -> list[tuple[str, str]]:
    """Строки шапки как (вид, текст): вид b — заголовок жирным, l — подпись строки жирным, t — обычный текст."""
    day, cfg = ctx.day, ctx.settings.summary
    icon, title = verdict(incidents, checks)
    bad = [c for c in checks if c["status"] in ("fail", "warn")]
    rows = [("b", f"{icon} ПРАЙМ · {ctx.report_date:%d.%m.%Y} — {title}"),
            ("t", f"Данные за {WEEKDAYS[day.weekday()]} {day:%d.%m} · проверки данных "
                  f"{len(checks) - len(bad)}/{len(checks)}"),
            ("t", "")]

    for incident in incidents:
        if incident["new"]:
            rows.append(("l", f"Что случилось: |{incident['title']} — {incident['what']}."))
        else:
            rows.append(("l", f"Продолжается: |{incident['title']} с {incident['started']:%d.%m} "
                              f"({incident['days']}-й день), сегодня {incident['what']}. "
                              "Отдельного сообщения нет — см. первое."))
        if incident.get("why"):
            rows.append(("l", f"За счёт чего: |{incident['why']}."))
    own_bad = [c for c in bad if not is_external(c)]
    for check in own_bad:
        rows.append(("l", f"Данные: |{check['detail']}"))
    for check in bad:
        if is_external(check):
            rows.append(("l", f"Внешние данные: |{check['detail']}"))
    if incidents or bad:
        rows.append(("t", ""))

    revenue = _key(m, "revenue_7d", lambda v: short(v) + " ₽")
    revenue_change = change(m["revenue_7d"]["value"], m["revenue_prev_7d"]["value"])
    net = None
    if m["new_subs_7d"]["value"] is not None and m["cancellations_7d"]["value"] is not None:
        net = m["new_subs_7d"]["value"] - m["cancellations_7d"]["value"]
    rows.append(("l", f"Выручка за неделю: |{revenue}" + (f" ({revenue_change} к прошлой)" if revenue_change else "")))
    rows.append(("l", f"Подписки: |{_key(m, 'active_subs', short)}"
                      + (f" · за неделю {net:+,.0f}".replace(",", " ") if net is not None else "")))
    rows.append(("l", f"Отток за неделю: |{_key(m, 'churn_7d', pct)}"))
    if m["stickiness"]["value"] is not None:
        rows.append(("l", f"Активность DAU/MAU: |{_key(m, 'stickiness', pct)}"))
    rows.append(("t", ""))

    actions = [i["hint"] for i in incidents if i["new"]]
    if any(not i["new"] for i in incidents) and not actions:
        actions.append("новых действий нет, инцидент разбирается по первому сообщению.")
    if own_bad:
        actions.append(cfg.get("data_action", "не делать выводов по помеченным ⚠️ метрикам за этот день."))
    if actions:
        rows.append(("l", "Что делать: |" + " ".join(a[0].upper() + a[1:] for a in actions)))
    else:
        rows.append(("l", "Что делать: |ничего, действий не требуется."))
    if cfg.get("dashboard_url"):
        rows.append(("t", f"📊 Подробно — дашборд: {cfg['dashboard_url']}"))
    return rows


def format_summary(ctx: Context, m: dict, checks: list[dict], factors: dict, alerts: list[dict],
                   notes: list[str] | None, incidents: list[dict]) -> tuple[str, str]:
    """(текст без разметки — для файла, дашборда и --no-send; HTML — для Telegram)."""
    rows = summary_lines(ctx, m, checks, incidents)
    details = format_report(ctx, m, checks, factors, alerts, notes)

    plain = "\n".join(text.replace("|", "") for _, text in rows) + "\n\n—— Детали ——\n" + details

    out = []
    for kind, text in rows:
        if kind == "b":
            out.append(f"<b>{escape(text)}</b>")
        elif kind == "l" and "|" in text:
            label, rest = text.split("|", 1)
            out.append(f"<b>{escape(label.strip())}</b> {escape(rest)}")
        else:
            out.append(escape(text))
    head = "\n".join(out)
    # Лимит Telegram — 4096 символов. Тег обрезать нельзя, поэтому режем детали по строкам,
    # и считаем длину уже после экранирования: «<» превращается в «&lt;» и удлиняет текст.
    def wrap(body: str) -> str:
        return f"{head}\n\n<blockquote expandable>{escape(body)}</blockquote>"

    html_text, lines = wrap(details), details.split("\n")
    while len(html_text) > TG_LIMIT and len(lines) > 1:
        lines = lines[:max(1, len(lines) * 9 // 10)]
        html_text = wrap("\n".join(lines) + "\n…полностью — в дашборде")
    return plain, html_text
