"""Правила аномалий и предупреждения.

Порог: значение дня сравнивается с медианой похожих дней за baseline_weeks недель
(см. baseline.py). Тревога — если робастный z по модулю не меньше z_threshold
и отклонение от медианы не меньше min_rel_change. Оба условия из config.toml.

Одно событие — одно сообщение: правило срабатывает, только если в предыдущие
cooldown_days дней оно не было аномальным. Состояние не хранится, а пересчитывается
по данным, поэтому это работает и для replay подряд, и для отчёта за любую дату.
"""

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Callable

from statistics import median

from prime.baseline import Score, robust_score, similar_days
from prime.checks import day_quality
from prime.context import Context

log = logging.getLogger(__name__)


def _ratio(a, b):
    return None if a is None or not b else a / b


def _count_noise(ctx: Context, day: date, med: float) -> float:
    """Для счётчиков (отмены, DAU): разброс случайного числа событий ~ √среднего (Пуассон)."""
    return math.sqrt(max(med, 1.0))


def _revenue_noise(ctx: Context, day: date, med: float) -> float:
    """Для выручки: при n платежах случайный разброс суммы ~ медиана / √n."""
    n = ctx.value("payments_success", day) or 0
    return med / math.sqrt(n) if n else 0.0


def _share_noise(ctx: Context, day: date, med: float) -> float:
    """Для доли неуспешных платежей: разброс доли при n платежах ~ √(p(1−p)/n)."""
    n = (ctx.value("payments_success", day) or 0) + (ctx.value("payments_other", day) or 0)
    return math.sqrt(med * (1 - med) / n) if n else 0.0


@dataclass
class Rule:
    name: str
    title: str
    group: str                                   # группа данных из checks.py
    direction: str                               # up | down | both
    value: Callable[[Context, date], float | None]
    unit: str
    hint: str
    noise: Callable[[Context, date, float], float] | None = None


RULES = [
    Rule("cancellations_spike", "Всплеск отмен подписок", "subscriptions", "up",
         lambda c, d: c.value("subs_ended", d), "отмен",
         "Проверьте причины отмен (cancel_reason), изменения тарифов и последние рассылки.", _count_noise),
    Rule("revenue_drop", "Падение выручки", "payments", "down",
         lambda c, d: c.value("revenue", d), "₽",
         "Данные о платежах полные (проверки пройдены). Посмотрите число платежей и средний чек.",
         _revenue_noise),
    Rule("avg_payment_shift", "Сдвиг среднего платежа", "payments", "both",
         lambda c, d: _ratio(c.value("revenue", d), c.value("payments_success", d)), "₽",
         "Изменились цены тарифов или доля тарифов в платежах? Сверьте с таблицей tariffs."),
    Rule("failed_payments_up", "Рост доли неуспешных платежей", "payments", "up",
         lambda c, d: _ratio(c.value("payments_other", d),
                             (c.value("payments_success", d) or 0) + (c.value("payments_other", d) or 0)), "",
         "Проверьте способы оплаты (payment_method): не сломался ли один из них.", _share_noise),
    Rule("dau_drop", "Падение активности (DAU)", "sessions", "down",
         lambda c, d: c.value("dau", d), "клиентов",
         "Проверьте сессии по устройствам (device_type) и доступность сервисов.", _count_noise),
]


def evaluate(ctx: Context, rule: Rule, day: date) -> tuple[bool, Score | None, str]:
    """Аномален ли день по правилу. Дни с плохими данными не оцениваются и в базу не входят."""
    if not day_quality(ctx, day)[rule.group][0]:
        return False, None, ""
    value = rule.value(ctx, day)
    if value is None:
        return False, None, ""
    cfg = ctx.settings.alerts
    days, label = similar_days(day, ctx.nonworking, cfg["baseline_weeks"], cfg["min_baseline_days"])
    base = [rule.value(ctx, d) for d in days
            if d in ctx.raw.index and day_quality(ctx, d)[rule.group][0]]
    base = [v for v in base if v is not None]
    if len(base) < cfg["min_baseline_days"]:
        return False, None, label
    floor = rule.noise(ctx, day, median(base)) if rule.noise else 0.0
    score = robust_score(value, base, floor)
    big = abs(score.z) >= cfg["z_threshold"] and abs(score.rel) >= cfg["min_rel_change"]
    direction_ok = {"up": score.z > 0, "down": score.z < 0, "both": True}[rule.direction]
    return big and direction_ok, score, label


def _fmt(value: float, unit: str) -> str:
    if unit == "":
        return f"{value:.1%}".replace(".", ",")
    if unit == "₽":
        return f"{value:,.0f} ₽".replace(",", " ")
    return f"{value:,.0f} {unit}".replace(",", " ")


def business_alerts(ctx: Context) -> list[dict]:
    cooldown = ctx.settings.alerts["cooldown_days"]
    alerts = []
    for rule in RULES:
        anomalous, score, label = evaluate(ctx, rule, ctx.day)
        if not anomalous:
            continue
        earlier = [ctx.day - timedelta(days=k) for k in range(1, cooldown + 1)]
        repeat = [d for d in earlier if d in ctx.raw.index and evaluate(ctx, rule, d)[0]]
        if repeat:
            log.info("правило %s: аномалия продолжается с %s — повторно не сообщаем", rule.name, min(repeat))
            continue
        if score.rel >= 1 and score.median:
            how = f"в {score.value / score.median:.1f} раза выше обычного".replace(".", ",")
        else:
            how = f"на {abs(score.rel):.0%} {'выше' if score.z > 0 else 'ниже'} обычного"
        message = "\n".join([
            f"⚠️ {rule.title}",
            f"{ctx.day:%d.%m.%Y}: {_fmt(score.value, rule.unit)} — {how}",
            f"Обычно: {_fmt(score.median, rule.unit)} (медиана, {label}, {score.n} дн.), z = {score.z:.1f}",
            f"Что проверить: {rule.hint}",
        ])
        alerts.append({"rule": rule.name, "kind": "business", "value": score.value,
                       "baseline": score.median, "score": score.z, "message": message})
        log.info("правило %s сработало: %.2f против %.2f, z=%.1f", rule.name, score.value, score.median, score.z)
    return alerts


def data_alert(ctx: Context, checks: list[dict]) -> dict | None:
    """Одно предупреждение о качестве данных вместо выводов о бизнесе."""
    failed = [c for c in checks if c["status"] == "fail"]
    if not failed:
        return None
    groups = sorted({c["group"] for c in failed if c["group"]})
    yesterday = day_quality(ctx, ctx.day - timedelta(days=1)) if ctx.day - timedelta(days=1) in ctx.raw.index else {}
    if groups and all(g in yesterday and not yesterday[g][0] for g in groups):
        log.info("проблема с данными продолжается со вчера — отдельное предупреждение не отправляем")
        return None
    names ={"payments": "платежи", "subscriptions": "подписки", "sessions": "сессии"}
    lines = [f"🛠 Проблема с данными за {ctx.day:%d.%m.%Y}"]
    lines += [f"• {c['detail']}" for c in failed]
    if groups:
        lines.append("Метрики по группам «" + "», «".join(names[g] for g in groups)
                     + "» помечены недостоверными, бизнес-алёрты по ним не формировались.")
    return {"rule": "data_quality", "kind": "data", "value": len(failed), "baseline": None,
            "score": None, "message": "\n".join(lines)}
