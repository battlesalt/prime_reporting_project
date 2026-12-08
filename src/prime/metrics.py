"""Витрина метрик: за день и за неделю, закончившуюся этим днём.

Зерно: день (по поясу из config.toml) и 7 дней. Определения — в README, раздел «Метрики».
Метрика помечается недостоверной, если хотя бы один нужный ей день не прошёл проверку качества.
"""

from datetime import timedelta

from prime.checks import bad_days
from prime.context import Context


def _sum(ctx: Context, column: str, days) -> float | None:
    values = [ctx.value(column, d) for d in days]
    return None if any(v is None for v in values) else float(sum(values))


def _ratio(a, b):
    return None if a is None or not b else a / b


def compute(ctx: Context) -> list[dict]:
    day = ctx.day
    week, prev = ctx.week(), ctx.week(day - timedelta(days=7))
    pay_ok_day = not bad_days(ctx, [day], "payments")
    pay_ok_weeks = not bad_days(ctx, week + prev, "payments")
    subs_ok_day = not bad_days(ctx, [day], "subscriptions")
    subs_ok_weeks = not bad_days(ctx, week + prev, "subscriptions")
    sess_ok = not bad_days(ctx, [day], "sessions")

    success = ctx.value("payments_success", day)
    other = ctx.value("payments_other", day)
    cancel_7d = _sum(ctx, "subs_ended", week)
    active_week_ago = ctx.value("active_end", day - timedelta(days=7))
    dau = ctx.value("dau", day)

    rows = [
        # name, title, value, reliable
        ("revenue_day", "Выручка за день, ₽", ctx.value("revenue", day), pay_ok_day),
        ("revenue_7d", "Выручка за 7 дней, ₽", _sum(ctx, "revenue", week), pay_ok_weeks),
        ("revenue_prev_7d", "Выручка за предыдущие 7 дней, ₽", _sum(ctx, "revenue", prev), pay_ok_weeks),
        ("payments_day", "Успешных платежей за день", success, pay_ok_day),
        ("avg_payment_day", "Средний платёж, ₽", _ratio(ctx.value("revenue", day), success), pay_ok_day),
        ("failed_share_day", "Доля неуспешных платежей", _ratio(other, (success or 0) + (other or 0)), pay_ok_day),
        ("active_subs", "Активных подписок на конец дня", ctx.value("active_end", day), subs_ok_day),
        ("new_subs_day", "Новых подписок за день", ctx.value("subs_started", day), subs_ok_day),
        ("new_subs_7d", "Новых подписок за 7 дней", _sum(ctx, "subs_started", week), subs_ok_weeks),
        ("new_subs_prev_7d", "Новых подписок за предыдущие 7 дней", _sum(ctx, "subs_started", prev), subs_ok_weeks),
        ("cancellations_day", "Отмен за день", ctx.value("subs_ended", day), subs_ok_day),
        ("cancellations_7d", "Отмен за 7 дней", cancel_7d, subs_ok_weeks),
        ("cancellations_prev_7d", "Отмен за предыдущие 7 дней", _sum(ctx, "subs_ended", prev), subs_ok_weeks),
        # Отток за неделю: отмены недели / активные на начало недели
        ("churn_7d", "Отток за 7 дней", _ratio(cancel_7d, active_week_ago), subs_ok_weeks),
        ("expensive_share_7d", "Доля отмен «дорого» за 7 дней",
         _ratio(_sum(ctx, "subs_ended_expensive", week), cancel_7d), subs_ok_weeks),
        ("dau_day", "Активных клиентов за день (DAU)", dau, sess_ok),
        ("mau", "Активных клиентов за 30 дней (MAU)", ctx.mau, sess_ok),
        ("stickiness", "DAU/MAU", _ratio(dau, ctx.mau), sess_ok),
        ("tickets_day", "Обращений в поддержку за день", ctx.value("tickets_created", day), True),
    ]
    return [{"name": n, "title": t, "value": v, "reliable": bool(ok) and v is not None} for n, t, v, ok in rows]


def as_dict(metrics: list[dict]) -> dict[str, dict]:
    return {m["name"]: m for m in metrics}
