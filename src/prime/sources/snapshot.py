"""Снимок данных из практикума Л9 (payments.csv, subscriptions.csv) вместо учебной базы.

Нужен для тестов и для демонстрации без сети. Считает те же дневные агрегаты,
что и prime_db.py, но в pandas. Сессий и обращений в снимке нет — эти поля пустые.
"""

import logging
from datetime import date, timedelta

import pandas as pd

from prime.config import Settings

log = logging.getLogger(__name__)


def _local_day(ts: pd.Series, settings: Settings) -> pd.Series:
    return ts.dt.tz_convert(settings.timezone).dt.date


def load_daily(settings: Settings, start: date, end: date) -> pd.DataFrame:
    pay = pd.read_csv(settings.snapshot_dir / "payments.csv")
    pay["paid_at"] = pd.to_datetime(pay["paid_at"], utc=True)
    subs = pd.read_csv(settings.snapshot_dir / "subscriptions.csv")
    for col in ("started_at", "ended_at"):
        subs[col] = pd.to_datetime(subs[col], utc=True)

    pay["day"] = _local_day(pay["paid_at"], settings)
    pay = pay[(pay["day"] >= start) & (pay["day"] <= end)]
    ok = pay["status"] == "success"
    payments = pd.DataFrame({
        "payments_success": ok.groupby(pay["day"]).sum(),
        "payments_other": (~ok).groupby(pay["day"]).sum(),
        "revenue": pay["amount"].where(ok, 0).groupby(pay["day"]).sum(),
        "last_payment_at": pay.groupby("day")["paid_at"].max().map(lambda t: t.isoformat()),
    })

    subs["start_day"] = _local_day(subs["started_at"], settings)
    subs["end_day"] = _local_day(subs["ended_at"], settings)
    started = subs.groupby("start_day").size().rename("subs_started")
    ended = subs.dropna(subset=["ended_at"]).groupby("end_day").size().rename("subs_ended")

    days = pd.Index([start + timedelta(days=i) for i in range((end - start).days + 1)], name="day")
    frame = pd.DataFrame(index=days).join(payments).join(started).join(ended)
    counts = ["payments_success", "payments_other", "revenue", "subs_started", "subs_ended"]
    frame[counts] = frame[counts].fillna(0)

    before = subs["start_day"] < start
    still = subs["end_day"].isna() | (subs["end_day"] >= start)
    frame["active_end"] = int((before & still).sum()) + (frame["subs_started"] - frame["subs_ended"]).cumsum()
    frame["subs_ended_expensive"] = None  # причины отмены в снимке нет
    frame["dau"] = None                   # сессий в снимке нет
    frame["tickets_created"] = None       # обращений в снимке нет

    log.info("снимок: %s — %s, %d дней", start, end, len(frame))
    return frame.reset_index()


def load_mau(settings: Settings, day: date) -> int | None:
    return None


def load_cancel_channels(settings: Settings, day: date, base_days: int) -> pd.DataFrame | None:
    return None  # в снимке Л9 нет таблицы clients: канал взять неоткуда
