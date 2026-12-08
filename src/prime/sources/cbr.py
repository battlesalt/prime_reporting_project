"""Курсы валют ЦБ РФ на дату (как в практикуме Л10).

ЦБ устанавливает курс на дату d накануне, поэтому курс на день, который описывает
отчёт, к моменту отчёта уже известен: заглядывания в будущее нет.
На выходные и праздники ЦБ курс не устанавливает — в ответе будет дата последнего курса (cbr_date).
"""

import xml.etree.ElementTree as ET
from datetime import date, datetime

import pandas as pd

from prime.fetch import get

URL = "https://www.cbr.ru/scripts/XML_daily.asp"


def rates_on(day: date, currencies: tuple[str, ...]) -> pd.DataFrame:
    """Сколько рублей стоит одна единица валюты на день day."""
    content = get(URL, {"date_req": day.strftime("%d/%m/%Y")})
    # Отдаём парсеру байты: кодировку windows-1251 он прочитает из первой строки ответа
    root = ET.fromstring(content)
    cbr_date = datetime.strptime(root.get("Date"), "%d.%m.%Y").date()

    rows = []
    for valute in root.iter("Valute"):
        currency = valute.findtext("CharCode")
        if currency in currencies:
            rate = float(valute.findtext("VunitRate").replace(",", "."))  # у ЦБ запятая
            rows.append({"on_date": day, "cbr_date": cbr_date, "currency": currency, "rate": rate})
    if not rows:
        raise ValueError(f"ЦБ не вернул курсы {currencies} на {day}")
    return pd.DataFrame(rows)
