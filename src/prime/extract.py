"""Загрузка в локальное хранилище: только то, чего там ещё нет.

Дни из учебной базы не меняются, поэтому загруженный день повторно не запрашивается.
Повторная обработка того же дня отчёта в базу вообще не ходит — всё берётся из data/prime.sqlite.
"""

import logging
from datetime import date, timedelta

from prime.config import Settings
from prime.sources import calendar, cbr, prime_db, snapshot
from prime.store import Store

log = logging.getLogger(__name__)


def _source(settings: Settings):
    return {"db": prime_db, "snapshot": snapshot}[settings.source]


def _ranges(days: list[date]) -> list[tuple[date, date]]:
    """[1, 2, 3, 7, 8] -> [(1, 3), (7, 8)]: подряд идущие дни грузим одним запросом."""
    result = []
    for d in days:
        if result and d == result[-1][1] + timedelta(days=1):
            result[-1] = (result[-1][0], d)
        else:
            result.append((d, d))
    return result


def ensure_raw(store: Store, settings: Settings, start: date, end: date) -> None:
    have = store.loaded_days(start, end)
    missing = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    missing = [d for d in missing if d not in have]
    if not missing:
        log.info("учебная база: все дни %s — %s уже загружены", start, end)
        return
    for a, b in _ranges(missing):
        store.upsert_raw(_source(settings).load_daily(settings, a, b))


def ensure_mau(store: Store, settings: Settings, day: date) -> int | None:
    if not settings.mau:
        return None
    value = store.get_mau(day)
    if value is None:
        value = _source(settings).load_mau(settings, day)
        if value is not None:
            store.set_mau(day, value)
    return value


def ensure_calendar(store: Store, settings: Settings, start: date, end: date) -> tuple[dict[date, bool], str]:
    """Календарь на период и откуда он: api или fallback (суббота и воскресенье)."""
    known = store.calendar(start, end)
    n_days = (end - start).days + 1
    stale_years = sorted({d.year for d, (_, source) in known.items() if source != "api"}
                         | {(start + timedelta(days=i)).year for i in range(n_days)
                            if start + timedelta(days=i) not in known})
    for year in stale_years:
        try:
            store.save_calendar(calendar.year_days(year, settings.calendar_country), "api")
            log.info("календарь: %d год загружен", year)
        except Exception as error:
            log.warning("календарь: %d год не получен (%s), считаем выходными субботу и воскресенье",
                        year, type(error).__name__)
            store.save_calendar(calendar.fallback_days(date(year, 1, 1), date(year, 12, 31)), "fallback")
    known = store.calendar(start, end)
    source = "api" if all(s == "api" for _, s in known.values()) else "fallback"
    return {d: n for d, (n, _) in known.items()}, source


def ensure_fx(store: Store, settings: Settings, days: list[date]) -> dict:
    """Курсы на нужные дни: {(день, валюта): (дата курса ЦБ, курс)}. Пусто — ЦБ не ответил."""
    result = {}
    for day in days:
        if any(store.get_fx(day, c) is None for c in settings.currencies):
            try:
                store.save_fx(cbr.rates_on(day, settings.currencies))
            except Exception as error:
                log.warning("ЦБ: курсы на %s не получены (%s)", day, type(error).__name__)
                continue
        for c in settings.currencies:
            value = store.get_fx(day, c)
            if value is not None:
                result[(day, c)] = value
    return result
