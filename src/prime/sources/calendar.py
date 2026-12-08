"""Производственный календарь (isdayoff.ru): рабочий день или нет.

Ответ на год — строка из цифр, по одной на день: 0 — рабочий, 1 — нерабочий.
Календарь известен заранее (постановление о переносах выходит за год),
поэтому заглядывания в будущее здесь нет.
"""

from datetime import date, timedelta

from prime.fetch import get

URL = "https://isdayoff.ru/api/getdata"


def year_days(year: int, country: str = "ru") -> dict[date, bool]:
    """{день: нерабочий ли он} на весь год."""
    body = get(URL, {"year": year, "cc": country}).decode().strip()
    first = date(year, 1, 1)
    n_days = (date(year + 1, 1, 1) - first).days
    # Коды ошибок сервиса (100, 101, 199) короче года — их отличаем по длине
    if len(body) != n_days or set(body) - {"0", "1"}:
        raise ValueError(f"isdayoff: неожиданный ответ на {year} год: {body[:20]!r}")
    return {first + timedelta(days=i): ch == "1" for i, ch in enumerate(body)}


def fallback_days(start: date, end: date) -> dict[date, bool]:
    """Запасной вариант, если API не ответил: выходные — суббота и воскресенье, праздников нет."""
    return {start + timedelta(days=i): (start + timedelta(days=i)).weekday() >= 5
            for i in range((end - start).days + 1)}
