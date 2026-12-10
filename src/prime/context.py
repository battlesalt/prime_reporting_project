"""Всё, что известно на момент отчёта: один объект вместо десятка параметров."""

from dataclasses import dataclass, field
from datetime import date, timedelta

import pandas as pd

from prime.config import Settings


@dataclass
class Context:
    settings: Settings
    report_date: date            # когда отчёт читают
    day: date                    # какой день описывает: report_date − 1
    raw: pd.DataFrame            # дневные агрегаты, индекс — дата; только дни ≤ day
    nonworking: dict[date, bool]
    calendar_source: str         # api | fallback
    fx: dict                     # {(день, валюта): (дата курса ЦБ, курс)}
    mau: int | None
    sber: dict = field(default_factory=dict)      # результат extract.ensure_sberindex
    quality: dict = field(default_factory=dict)  # {день: {группа: (ok, причины)}}, заполняет checks.py
    evals: dict = field(default_factory=dict)    # кэш оценок правил на один отчёт, заполняет anomalies.py

    def week(self, end: date | None = None) -> list[date]:
        end = end or self.day
        return [end - timedelta(days=i) for i in range(6, -1, -1)]

    def value(self, column: str, day: date):
        if day not in self.raw.index:
            return None
        v = self.raw.at[day, column]
        return None if pd.isna(v) else v
