"""Правила аномалий и инциденты.

Порог. Значение дня сравнивается с медианой похожих дней за baseline_weeks недель
(см. baseline.py). День аномален, если робастный |z| не меньше z_threshold и отклонение
от медианы не меньше min_rel_change. Оба порога лежат в config.toml.

Инцидент по бизнес-правилу — серия аномальных дней одного правила; пауза до cooldown_days
дней серию не рвёт. Сообщения по инциденту:
  - первое — в день начала;
  - «усиление» — если отклонение от обычного выросло в escalation_factor раз против
    последнего сообщения (или сменило знак): иначе более тяжёлое событие тонуло бы
    в уже открытом;
  - в остальные дни сводка пишет «продолжается с …», отдельного сообщения нет.

Проблема с данными — серия подряд идущих плохих дней одной группы данных (платежи,
подписки, сессии). Первое сообщение — в первый день, напоминание — каждые
data_reminder_days дней, «данные восстановлены» — в первый хороший день после серии.
Здесь серию рвёт уже один хороший день: сбой выгрузки либо есть, либо нет,
а пороги, на которых «дребезжит» бизнес-показатель, к нему не относятся.

Состояние нигде не хранится: инциденты каждый раз пересчитываются по данным.
Поэтому результат не зависит от порядка запусков: replay подряд и отчёт за произвольную
дату дают одно и то же.
"""

import logging
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median
from typing import Callable

from prime.baseline import Score, robust_score, similar_days
from prime.checks import GROUPS, day_quality
from prime.context import Context

log = logging.getLogger(__name__)

MAX_INCIDENT_DAYS = 45  # глубже в историю инцидент не прослеживаем
GROUP_NAMES = {"payments": "платежи", "subscriptions": "подписки", "sessions": "сессии"}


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


def _evaluated(ctx: Context, rule: Rule, day: date) -> tuple[bool, Score | None, str]:
    """evaluate с кэшем на время одного отчёта: цепочку инцидента обходим по тем же дням."""
    key = (rule.name, day)
    if key not in ctx.evals:
        ctx.evals[key] = evaluate(ctx, rule, day)
    return ctx.evals[key]


def _fmt(value: float, unit: str) -> str:
    if unit == "":
        return f"{value:.1%}".replace(".", ",")
    if unit == "₽":
        return f"{value:,.0f} ₽".replace(",", " ")
    return f"{value:,.0f} {unit}".replace(",", " ")


def _num(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def _how(score: Score) -> str:
    if score.rel >= 1 and score.median:
        return f"в {_num(score.value / score.median)} раза выше обычного"
    return f"на {abs(score.rel):.0%} {'выше' if score.z > 0 else 'ниже'} обычного"


# --- бизнес-правила: инциденты и усиление -------------------------------------------------

def _chain(ctx: Context, rule: Rule, day: date) -> list[tuple[date, Score]]:
    """Аномальные дни инцидента по возрастанию; последний — day (он аномален)."""
    cooldown = ctx.settings.alerts["cooldown_days"]
    chain = [(day, _evaluated(ctx, rule, day)[1])]
    current = day
    while len(chain) < MAX_INCIDENT_DAYS:
        found = None
        for k in range(1, cooldown + 1):
            d = current - timedelta(days=k)
            if d not in ctx.raw.index:
                continue
            anomalous, score, _ = _evaluated(ctx, rule, d)
            if anomalous:
                found = (d, score)
                break
        if found is None:
            break
        chain.append(found)
        current = found[0]
    chain.reverse()
    return chain


def _message_days(chain: list[tuple[date, Score]], factor: float):
    """Дни инцидента, в которые уходит сообщение: начало и усиления.

    Каждый элемент: (день, оценка, предыдущее сообщение или None, если это начало).
    Смена знака отклонения — новое начало: это уже другая проблема.
    """
    result, last = [], None
    for day, score in chain:
        deviation = abs(score.value - score.median)
        if last is None or (score.z > 0) != (last[1].z > 0):
            result.append((day, score, None))
        elif deviation >= factor * abs(last[1].value - last[1].median):
            result.append((day, score, last))
        else:
            continue
        last = (day, score)
    return result


def _start_message(ctx: Context, rule: Rule, score: Score, label: str) -> str:
    return "\n".join([
        f"⚠️ {rule.title}",
        f"{ctx.day:%d.%m.%Y}: {_fmt(score.value, rule.unit)} — {_how(score)}",
        f"Обычно: {_fmt(score.median, rule.unit)} (медиана, {label}, {score.n} дн.), z = {score.z:.1f}",
        f"Что проверить: {rule.hint}",
    ])


def _escalation_message(ctx: Context, rule: Rule, score: Score, label: str, started: date,
                        previous: tuple[date, Score]) -> str:
    previous_day, previous_score = previous
    growth = abs(score.value - score.median) / abs(previous_score.value - previous_score.median)
    return "\n".join([
        f"⚠️ {rule.title} — усиление",
        f"{ctx.day:%d.%m.%Y}: {_fmt(score.value, rule.unit)} — {_how(score)}",
        f"Отклонение от обычного выросло в {_num(growth)} раза с прошлого сообщения "
        f"({previous_day:%d.%m}: {_fmt(previous_score.value, rule.unit)}); событие идёт с {started:%d.%m}.",
        f"Обычно: {_fmt(score.median, rule.unit)} (медиана, {label}, {score.n} дн.), z = {score.z:.1f}",
        f"Что проверить: {rule.hint}",
    ])


def business_findings(ctx: Context) -> tuple[list[dict], list[str], list[dict]]:
    """Сообщения по бизнес-правилам, строки «продолжается» для сводки и открытые инциденты для её шапки."""
    factor = ctx.settings.alerts.get("escalation_factor", 2.0)
    alerts, notes, incidents = [], [], []
    for rule in RULES:
        anomalous, score_today, label = _evaluated(ctx, rule, ctx.day)
        if not anomalous:
            continue
        chain = _chain(ctx, rule, ctx.day)
        started = chain[0][0]
        today = next((m for m in _message_days(chain, factor) if m[0] == ctx.day), None)
        n = (ctx.day - started).days + 1
        # Для шапки сводки: что случилось и что делать. Отдельных сообщений это не добавляет.
        incidents.append({"rule": rule.name, "title": rule.title, "hint": rule.hint, "started": started,
                          "days": n, "new": today is not None,
                          "what": f"{_fmt(score_today.value, rule.unit)} при обычных "
                                  f"{_fmt(score_today.median, rule.unit)} ({_how(score_today)})"})
        if today is None:
            notes.append(f"{rule.title}: продолжается с {started:%d.%m} ({n}-й день)")
            log.info("правило %s: инцидент с %s продолжается (%d-й день), без нового сообщения",
                     rule.name, started, n)
            continue
        _, score, previous = today
        if previous is None:
            message = _start_message(ctx, rule, score, label)
        else:
            message = _escalation_message(ctx, rule, score, label, started, previous)
        alerts.append({"rule": rule.name, "kind": "business", "value": score.value,
                       "baseline": score.median, "score": score.z, "message": message})
        log.info("правило %s сработало%s: %.2f против %.2f, z=%.1f", rule.name,
                 " (усиление)" if previous else "", score.value, score.median, score.z)
    return alerts, notes, incidents


# --- проблемы с данными: начало, напоминание, восстановление ------------------------------

def _bad_run(ctx: Context, group: str, day: date) -> list[date]:
    """Подряд идущие плохие дни группы данных, заканчивающиеся в day, по возрастанию."""
    run, d = [], day
    while d in ctx.raw.index and not day_quality(ctx, d)[group][0] and len(run) < MAX_INCIDENT_DAYS:
        run.append(d)
        d -= timedelta(days=1)
    return run[::-1]


def data_findings(ctx: Context) -> tuple[list[dict], list[str]]:
    day = ctx.day
    every = ctx.settings.alerts.get("data_reminder_days", 3)
    quality = day_quality(ctx, day)
    fresh, again, quiet, recovered, bad = [], [], [], [], []
    for group in GROUPS:
        ok, reasons = quality[group]
        if not ok:
            bad.append(group)
            run = _bad_run(ctx, group, day)
            if len(run) == 1:
                fresh.append((group, reasons))
            elif len(run) % every == 0:
                again.append((group, run[0], len(run)))
            else:
                quiet.append((group, run[0], len(run)))
            continue
        yesterday = day - timedelta(days=1)
        if yesterday in ctx.raw.index and not day_quality(ctx, yesterday)[group][0]:
            run = _bad_run(ctx, group, yesterday)
            recovered.append((group, run[0], run[-1]))

    alerts, notes = [], []
    if fresh or again:
        lines = [f"🛠 Проблема с данными за {day:%d.%m.%Y}"]
        for _, reasons in fresh:
            lines += [f"• {text}" for _, text in reasons]
        for group, start, n in again:
            lines.append(f"• {GROUP_NAMES[group]}: проблема продолжается, {n}-й день (с {start:%d.%m.%Y})")
        lines.append("Метрики по группам «" + "», «".join(GROUP_NAMES[g] for g in bad)
                     + "» помечены недостоверными, бизнес-алёрты по ним не формировались.")
        alerts.append({"rule": "data_quality", "kind": "data", "value": len(fresh) + len(again),
                       "baseline": None, "score": None, "message": "\n".join(lines)})
        log.info("проблема с данными: новые %s, напоминание %s",
                 [g for g, _ in fresh], [g for g, _, _ in again])
    for group, start, n in quiet:
        notes.append(f"Проблема с данными ({GROUP_NAMES[group]}): продолжается с {start:%d.%m} ({n}-й день)")
        log.info("проблема с данными (%s) идёт с %s, %d-й день — отдельное сообщение не отправляем",
                 group, start, n)
    if recovered:
        lines = [f"✅ Данные восстановлены за {day:%d.%m.%Y}"]
        for group, start, end in recovered:
            lines.append(f"• {GROUP_NAMES[group]}: проблема была с {start:%d.%m} по {end:%d.%m} "
                         f"({(end - start).days + 1} дн.)")
            notes.append(f"Данные восстановлены ({GROUP_NAMES[group]}): проблема была с {start:%d.%m} по {end:%d.%m}")
        alerts.append({"rule": "data_recovered", "kind": "info", "value": len(recovered),
                       "baseline": None, "score": None, "message": "\n".join(lines)})
    return alerts, notes


# --- вход для pipeline ---------------------------------------------------------------------

@dataclass
class Findings:
    alerts: list[dict] = field(default_factory=list)   # что отправить отдельными сообщениями
    notes: list[str] = field(default_factory=list)     # строки для сводки: продолжается / восстановлено
    incidents: list[dict] = field(default_factory=list)  # открытые бизнес-инциденты для шапки сводки


def analyze(ctx: Context) -> Findings:
    data_alerts, data_notes = data_findings(ctx)
    business_alerts, business_notes, incidents = business_findings(ctx)
    return Findings(alerts=data_alerts + business_alerts, notes=data_notes + business_notes,
                    incidents=incidents)
