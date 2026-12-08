"""СберИндекс: помесячные наборы в CSV (по ссылке сразу скачивается файл).

Формат: разделитель «;», UTF-8 с BOM, колонки date;category;value.
Дата — первое число месяца, к которому относится значение.

Заглядывание в будущее: данные выходят с задержкой (9 декабря последним был октябрь)
и пересматриваются. Поэтому в отчёт за день d идёт последний месяц, который к d
уже был опубликован по правилу «конец месяца + publication_lag_days».
Пересмотры так не устранить: история скачана сегодня и уже уточнена — это ограничение в README.
"""

import io
from calendar import monthrange
from datetime import date, timedelta

import pandas as pd

from prime.fetch import get

URL = "https://sberindex.ru/api/dataset/deprecated/csv/ru/{dataset}.csv"


def download(dataset: str) -> pd.DataFrame:
    content = get(URL.format(dataset=dataset))
    frame = pd.read_csv(io.BytesIO(content), sep=";", encoding="utf-8-sig")
    missing = {"date", "category", "value"} - set(frame.columns)
    if missing:
        raise ValueError(f"СберИндекс {dataset}: в файле нет колонок {sorted(missing)}")
    frame["month"] = pd.to_datetime(frame["date"]).dt.date
    frame["value"] = pd.to_numeric(frame["value"], errors="raise")
    if frame.empty:
        raise ValueError(f"СберИндекс {dataset}: пустой файл")
    return frame[["month", "category", "value"]]


def published_by(month: date, lag_days: int) -> date:
    """С какого дня значение за месяц считаем известным."""
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    return last_day + timedelta(days=lag_days)


def as_of(frame: pd.DataFrame, day: date, lag_days: int, categories: list[str]) -> dict | None:
    """Последний опубликованный к дню day месяц и изменения к прошлому месяцу и году.

    {"month": date, "values": {категория: (значение, к прошлому месяцу, к прошлому году)}}
    """
    known = frame[frame["month"].map(lambda m: published_by(m, lag_days) <= day)]
    if known.empty:
        return None
    month = max(known["month"])
    prev_month = (month.replace(day=1) - timedelta(days=1)).replace(day=1)
    prev_year = month.replace(year=month.year - 1)

    def value(m: date, category: str) -> float | None:
        rows = known[(known["month"] == m) & (known["category"] == category)]
        return None if rows.empty else float(rows["value"].iloc[0])

    values = {}
    for category in categories:
        current = value(month, category)
        if current is None:
            continue
        mom, yoy = value(prev_month, category), value(prev_year, category)
        values[category] = (current,
                            current / mom - 1 if mom else None,
                            current / yoy - 1 if yoy else None)
    return {"month": month, "values": values} if values else None
