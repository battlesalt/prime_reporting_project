"""Загрузка в локальное хранилище: только то, чего там ещё нет.

Дни из учебной базы не меняются, поэтому загруженный день повторно не запрашивается.
Повторная обработка того же дня отчёта в базу вообще не ходит — всё берётся из data/prime.sqlite.
"""

import logging
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from prime.config import Settings
from prime.sources import calendar, cbr, prime_db, sberindex, snapshot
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


def ensure_cancel_channels(store: Store, settings: Settings, day: date) -> pd.DataFrame | None:
    """Отмены по каналам за день — только когда о них спрашивают (день всплеска отмен), с кэшем в SQLite."""
    frame = store.cancel_channels(day)
    if frame is None:
        base_days = int(settings.alerts.get("channel_base_days", 28))
        frame = _source(settings).load_cancel_channels(settings, day, base_days)
        if frame is not None and not frame.empty:
            store.save_cancel_channels(day, frame)
    return frame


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


def ensure_sberindex(store: Store, settings: Settings, day: date) -> dict:
    """СберИндекс: скачать не чаще раза в refresh_days дней, иначе взять сохранённую копию.
    После неудачной попытки сайт не трогаем сутки: иначе каждый запуск replay ждёт тайм-ауты.
    status: fresh — скачан сейчас; cache — взята копия; missing — ни файла, ни копии; off — не настроен.
    """
    cfg = settings.sberindex
    if not cfg:
        return {"status": "off", "data": None, "loaded_at": None, "failed": False}
    dataset = cfg["dataset"]
    loaded_key = f"sberindex:{dataset}:loaded_at"
    failed_key = f"sberindex:{dataset}:failed_at"
    loaded = store.get_state(loaded_key)
    loaded_at = datetime.fromisoformat(loaded) if loaded else None
    failed_raw = store.get_state(failed_key)
    failed_at = datetime.fromisoformat(failed_raw) if failed_raw else None
    now = datetime.now(timezone.utc)

    status, failed = "cache", False
    due = loaded_at is None or now - loaded_at >= timedelta(days=cfg["refresh_days"])
    tried_recently = failed_at is not None and now - failed_at < timedelta(days=1)
    if due and tried_recently:
        failed = True
        log.info("СберИндекс %s: сайт не отвечал меньше суток назад, повторно не пробуем", dataset)
    elif due:
        try:
            store.save_sberindex(dataset, sberindex.download(dataset))
            store.set_state(loaded_key, now.isoformat(timespec="seconds"))
            loaded_at, status = now, "fresh"
            log.info("СберИндекс %s: файл скачан", dataset)
        except Exception as error:
            failed = True
            store.set_state(failed_key, now.isoformat(timespec="seconds"))
            log.warning("СберИндекс %s: не скачан (%s), берём сохранённую копию", dataset, type(error).__name__)
    else:
        log.info("СберИндекс %s: копия от %s, обновление раз в %d дн.", dataset, loaded_at.date(), cfg["refresh_days"])

    frame = store.sberindex(dataset)
    if frame.empty:
        return {"status": "missing", "data": None, "loaded_at": None, "failed": failed}
    data = sberindex.as_of(frame, day, cfg["publication_lag_days"], cfg["categories"])
    return {"status": status, "data": data, "loaded_at": loaded_at, "failed": failed}