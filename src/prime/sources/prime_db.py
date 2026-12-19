"""Учебная база ПРАЙМ: дневные агрегаты за период.

Считает база, а не ноутбук: в Python приезжают десятки строк (по строке на день),
а не миллионы сырых событий. Все значения — параметрами (:tz, :ts_from, :ts_to);
в текст запроса подставляется только имя схемы, и оно проверено в config.py.

Границы периода — моменты времени в выбранном поясе: [начало первого дня, начало дня после последнего).
"""

import logging
from datetime import date, datetime, time, timedelta

import pandas as pd

from prime.config import Settings, get_engine

log = logging.getLogger(__name__)

PAYMENTS = """
select (paid_at at time zone :tz)::date                         as day,
       count(*) filter (where status = 'success')               as payments_success,
       count(*) filter (where status <> 'success')              as payments_other,
       coalesce(sum(amount) filter (where status = 'success'), 0) as revenue,
       max(paid_at)                                             as last_payment_at
from {schema}.payments
where paid_at >= :ts_from and paid_at < :ts_to
group by 1
"""

STARTED = """
select (started_at at time zone :tz)::date as day, count(*) as subs_started
from {schema}.subscriptions
where started_at >= :ts_from and started_at < :ts_to
group by 1
"""

ENDED = """
select (ended_at at time zone :tz)::date                         as day,
       count(*)                                                  as subs_ended,
       count(*) filter (where cancel_reason = 'too_expensive')   as subs_ended_expensive
from {schema}.subscriptions
where ended_at >= :ts_from and ended_at < :ts_to
group by 1
"""

# Активные на начало периода. Дальше по дням: активные = база + накопленные (начались − закончились).
ACTIVE_BEFORE = """
select count(*) as active
from {schema}.subscriptions
where started_at < :ts_from and (ended_at is null or ended_at >= :ts_from)
"""

DAU = """
select (started_at at time zone :tz)::date as day, count(distinct client_id) as dau
from {schema}.service_usage
where started_at >= :ts_from and started_at < :ts_to
  and ended_at > started_at          -- битые сессии не считаем активностью (инвариант из С3)
group by 1
"""

TICKETS = """
select (created_at at time zone :tz)::date as day, count(*) as tickets_created
from {schema}.support_tickets
where created_at >= :ts_from and created_at < :ts_to
group by 1
"""

MAU = """
select count(distinct client_id) as mau
from {schema}.service_usage
where started_at >= :ts_from and started_at < :ts_to and ended_at > started_at
"""


# Отмены по каналу привлечения владельца подписки: за день и за базовый период перед ним.
# Канал — у клиента (clients.acquisition_channel), у части клиентов он пустой: это отдельная
# категория «без канала», а не потерянные строки (иначе сумма по каналам не сойдётся с итогом).
CANCEL_CHANNELS = """
select coalesce(c.acquisition_channel, 'без канала')                     as channel,
       count(*) filter (where s.ended_at >= :day_from)                   as day_n,
       count(*) filter (where s.ended_at <  :day_from)                   as base_n
from {schema}.subscriptions s
left join {schema}.clients c on c.client_id = s.owner_client_id
where s.ended_at >= :ts_from and s.ended_at < :ts_to
group by 1
"""


def _bounds(settings: Settings, start: date, end: date) -> dict:
    return {
        "tz": settings.timezone,
        "ts_from": datetime.combine(start, time(), settings.tz),
        "ts_to": datetime.combine(end + timedelta(days=1), time(), settings.tz),
    }


def _query(conn, sql: str, settings: Settings, params: dict) -> pd.DataFrame:
    from sqlalchemy import text

    used = {k: v for k, v in params.items() if f":{k}" in sql}  # только параметры этого запроса
    return pd.read_sql(text(sql.format(schema=settings.schema)), conn, params=used)


def load_daily(settings: Settings, start: date, end: date) -> pd.DataFrame:
    """По строке на каждый день периода, включая дни без единого события."""
    params = _bounds(settings, start, end)
    engine = get_engine(settings)
    try:
        with engine.connect() as conn:
            parts = [_query(conn, sql, settings, params) for sql in (PAYMENTS, STARTED, ENDED, DAU, TICKETS)]
            active_before = int(_query(conn, ACTIVE_BEFORE, settings, params)["active"].iloc[0])
    finally:
        # Соединение не держим: сервер общий на всю группу
        engine.dispose()

    days = pd.Index([start + timedelta(days=i) for i in range((end - start).days + 1)], name="day")
    frame = pd.DataFrame(index=days)
    for part in parts:
        part["day"] = pd.to_datetime(part["day"]).dt.date
        frame = frame.join(part.set_index("day"))

    # Дни, которых нет в результате group by, — это дни без событий, а не пропуск загрузки.
    counts = ["payments_success", "payments_other", "revenue", "subs_started", "subs_ended", "subs_ended_expensive"]
    frame[counts] = frame[counts].fillna(0)
    # Сессии и обращения: ноль тоже честный ноль — его поймает проверка качества.
    frame[["dau", "tickets_created"]] = frame[["dau", "tickets_created"]].fillna(0)
    frame["last_payment_at"] = frame["last_payment_at"].map(lambda t: None if pd.isna(t) else pd.Timestamp(t).isoformat())
    frame["active_end"] = active_before + (frame["subs_started"] - frame["subs_ended"]).cumsum()

    log.info("база: %s — %s, %d дней, платежей %d", start, end, len(frame),
             int(frame["payments_success"].sum() + frame["payments_other"].sum()))
    return frame.reset_index()


def load_mau(settings: Settings, day: date) -> int:
    """Уникальные активные клиенты за 30 дней, заканчивающихся днём day."""
    params = _bounds(settings, day - timedelta(days=29), day)
    engine = get_engine(settings)
    try:
        with engine.connect() as conn:
            return int(_query(conn, MAU, settings, params)["mau"].iloc[0])
    finally:
        engine.dispose()


def load_cancel_channels(settings: Settings, day: date, base_days: int) -> pd.DataFrame:
    """Отмены дня по каналам и среднее за base_days дней до него: channel, day_n, base_per_day."""
    params = _bounds(settings, day - timedelta(days=base_days), day)
    params["day_from"] = datetime.combine(day, time(), settings.tz)
    engine = get_engine(settings)
    try:
        with engine.connect() as conn:
            frame = _query(conn, CANCEL_CHANNELS, settings, params)
    finally:
        engine.dispose()
    frame["base_per_day"] = frame.pop("base_n") / base_days
    log.info("база: отмены по каналам за %s, каналов %d", day, len(frame))
    return frame
