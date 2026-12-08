"""Один вход в сеть для всего проекта: тайм-аут, повторы, офлайн-режим (как в практикуме Л10)."""

import logging
import os
import time

import requests

log = logging.getLogger(__name__)

# Проверять сертификаты сайтов через хранилище операционной системы, как это делает браузер.
# Свой список certifi у requests знает не все центры сертификации: например, на sberindex.ru
# без этого SSLError, хотя в браузере сайт открывается. Проверка сертификата при этом остаётся.
try:
    import truststore

    truststore.inject_into_ssl()
except ImportError:  # пакет не установлен — работаем со списком certifi
    pass

TIMEOUT = (3, 10)  # секунд: на соединение и на ответ
ATTEMPTS = 4
RETRY_STATUSES = {429, 500, 502, 503, 504}
HEADERS = {"User-Agent": "prime-monitor/0.1 (student project)"}


class Offline(requests.ConnectionError):
    """PRIME_OFFLINE=1: в сеть не ходим, вызывающий код получает обычную сетевую ошибку."""


def request(method: str, url: str, **kwargs) -> requests.Response:
    """Запрос с повторами. Повторяем только то, что имеет смысл повторять:
    обрыв, тайм-аут, 429 и 5xx. На 4xx ошибка сразу — повтор не поможет."""
    if os.environ.get("PRIME_OFFLINE") == "1":
        raise Offline("офлайн-режим: PRIME_OFFLINE=1")

    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.request(method, url, headers=HEADERS, timeout=TIMEOUT, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt == ATTEMPTS:
                raise
            wait = 2 ** (attempt - 1)
            # Пишем только тип ошибки: в тексте исключения бывает адрес с токеном
            log.warning("попытка %d: %s, ждём %d с", attempt, type(error).__name__, wait)
        else:
            if response.status_code not in RETRY_STATUSES or attempt == ATTEMPTS:
                response.raise_for_status()
                return response
            retry_after = response.headers.get("Retry-After", "")
            wait = int(retry_after) if retry_after.isdigit() else 2 ** (attempt - 1)
            log.warning("попытка %d: код %d, ждём %d с", attempt, response.status_code, wait)
        time.sleep(wait)
    raise AssertionError("недостижимо")


def get(url: str, params: dict | None = None) -> bytes:
    return request("GET", url, params=params).content
