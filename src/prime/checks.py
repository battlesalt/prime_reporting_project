"""Проверки качества данных. Идут до метрик и алёртов.

Каждая проверка относится к группе данных (платежи, подписки, сессии). Если группа
за день не прошла проверку, метрики этой группы помечаются недостоверными, бизнес-алёрты
по ним не формируются, а вместо них уходит предупреждение о качестве данных.
Так «платежи не загрузились» не превращается в «выручка упала до нуля».
"""

import logging
from datetime import date, datetime, timedelta
from statistics import median

from prime.baseline import similar_days
from prime.context import Context

log = logging.getLogger(__name__)

GROUPS = ("payments", "subscriptions", "sessions")


def _volume_baseline(ctx: Context, day: date, column) -> float | None:
    cfg = ctx.settings.alerts
    days, _ = similar_days(day, ctx.nonworking, cfg["baseline_weeks"], cfg["min_baseline_days"])
    values = [column(d) for d in days if d in ctx.raw.index]
    values = [v for v in values if v is not None]
    return median(values) if len(values) >= cfg["min_baseline_days"] else None


def day_quality(ctx: Context, day: date) -> dict[str, tuple[bool, list[str]]]:
    """Качество данных одного дня по группам: (в порядке ли, [(код, что не так)])."""
    if day in ctx.quality:
        return ctx.quality[day]
    cfg = ctx.settings.checks
    result = {}

    # Платежи: есть ли вообще, полный ли объём, выгружен ли день до конца
    def total(d):
        s, o = ctx.value("payments_success", d), ctx.value("payments_other", d)
        return None if s is None else s + (o or 0)

    problems = []
    n = total(day)
    if not n:
        problems.append(("missing", "платежей за день нет"))
    else:
        base = _volume_baseline(ctx, day, total)
        if base and n < cfg["min_volume_share"] * base:
            problems.append(("volume", f"платежей {n:.0f} при обычных {base:.0f} — похоже на неполную выгрузку"))
        last = ctx.value("last_payment_at", day)
        if last:
            local = datetime.fromisoformat(last).astimezone(ctx.settings.tz)
            if local.hour < cfg["last_event_hour"]:
                problems.append(("incomplete", f"последний платёж в {local:%H:%M} — день выгружен не целиком"))
    result["payments"] = (not problems, problems)

    # Подписки: в учебной базе каждый день кто-то подписывается
    started = ctx.value("subs_started", day)
    result["subscriptions"] = (bool(started), [] if started else [("missing", "нет ни одной новой подписки")])

    # Сессии: если источник их даёт
    dau = ctx.value("dau", day)
    if ctx.value("dau", day) is None and "dau" in ctx.raw and ctx.raw["dau"].isna().all():
        result["sessions"] = (True, [])  # в источнике сессий нет вовсе (снимок) — проверять нечего
    else:
        problems = []
        if not dau:
            problems.append(("missing", "сессий за день нет"))
        else:
            base = _volume_baseline(ctx, day, lambda d: ctx.value("dau", d))
            if base and dau < cfg["min_volume_share"] * base:
                problems.append(("volume", f"активных клиентов {dau:.0f} при обычных {base:.0f}"))
        result["sessions"] = (not problems, problems)

    ctx.quality[day] = result
    return result


def bad_days(ctx: Context, days: list[date], group: str) -> list[date]:
    return [d for d in days if not day_quality(ctx, d)[group][0]]


def _check(name, ok, value, detail, status_if_bad="fail", group=None):
    return {"name": name, "status": "ok" if ok else status_if_bad, "value": value, "detail": detail, "group": group}


def run_checks(ctx: Context) -> list[dict]:
    day, cfg = ctx.day, ctx.settings.checks
    q = day_quality(ctx, day)
    checks = []

    # 1–3. Платежи: наличие, объём, полнота дня (одна группа — три причины)
    reasons = dict(q["payments"][1])
    checks.append(_check("payments_present", "missing" not in reasons, ctx.value("payments_success", day),
                         reasons.get("missing", "платежи за день есть"), group="payments"))
    checks.append(_check("payments_volume", "volume" not in reasons, None,
                         reasons.get("volume", "объём платежей в норме"), group="payments"))
    checks.append(_check("payments_complete_day", "incomplete" not in reasons, None,
                         reasons.get("incomplete", "день выгружен целиком"), group="payments"))

    # 4. Правдоподобный средний платёж (сверка суммы и числа платежей)
    s, r = ctx.value("payments_success", day), ctx.value("revenue", day)
    avg = r / s if s else None
    ok = avg is None or cfg["avg_payment_min"] <= avg <= cfg["avg_payment_max"]
    checks.append(_check("avg_payment_range", ok, avg,
                         f"средний платёж {avg:.0f} ₽" if avg else "платежей нет", status_if_bad="warn"))

    # 5. Подписки
    ok, reasons = q["subscriptions"]
    checks.append(_check("subscriptions_present", ok, ctx.value("subs_started", day),
                         reasons[0][1] if reasons else "новые подписки есть", group="subscriptions"))

    # 6. Сессии
    ok, reasons = q["sessions"]
    checks.append(_check("sessions_volume", ok, ctx.value("dau", day),
                         reasons[0][1] if reasons else "активность в норме", group="sessions"))

    # 7. Полнота двух недель для недельных метрик и факторного анализа
    window = [day - timedelta(days=i) for i in range(1, 14)]
    gaps = sorted(set(bad_days(ctx, window, "payments")) | set(bad_days(ctx, window, "subscriptions")))
    checks.append(_check("two_weeks_complete", not gaps, len(gaps),
                         "за две недели проблемных дней нет" if not gaps
                         else "проблемные дни: " + ", ".join(f"{d:%d.%m}" for d in gaps), status_if_bad="warn"))

    # 8. Внешние данные: свежий курс ЦБ и производственный календарь из API
    usd = ctx.fx.get((day, "USD"))
    fresh = usd is not None and (day - usd[0]).days <= cfg["fx_max_age_days"]
    checks.append(_check("external_fx", fresh, usd[1] if usd else None,
                         f"курс ЦБ на {usd[0]:%d.%m}" if usd else "курсы ЦБ получить не удалось",
                         status_if_bad="warn"))
    checks.append(_check("external_calendar", ctx.calendar_source == "api", None,
                         "календарь из isdayoff.ru" if ctx.calendar_source == "api"
                         else "календарь недоступен: праздники не учтены, выходные — суббота и воскресенье",
                         status_if_bad="warn"))

    sber = ctx.sber or {}
    if sber.get("status") not in (None, "off"):
        if sber["status"] == "missing":
            ok, detail = False, "СберИндекс: данных нет — сайт не ответил, сохранённой копии нет"
        elif sber.get("failed"):
            when = f"{sber['loaded_at']:%d.%m.%Y}" if sber.get("loaded_at") else "неизвестной даты"
            ok, detail = False, f"СберИндекс не ответил, взята копия от {when}"
        elif sber["data"] is None:
            ok, detail = False, "СберИндекс: к этой дате ещё не опубликован ни один месяц"
        else:
            ok, detail = True, f"СберИндекс: данные за {sber['data']['month']:%m.%Y}"
        checks.append(_check("external_sberindex", ok, None, detail, status_if_bad="warn"))

    for c in checks:
        log.info("проверка %s: %s (%s)", c["name"], c["status"], c["detail"])
    return checks
