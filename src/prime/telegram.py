"""Отправка в Telegram: двух методов Bot API достаточно — sendMessage и sendPhoto.

Токен стоит прямо в адресе запроса, поэтому адрес нигде не логируем,
а фильтр из log.py дополнительно вымарывает токен из любых сообщений.
"""

import logging
from pathlib import Path

import requests

from prime.fetch import request

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
LIMIT = 4096  # максимум символов в одном сообщении


class TelegramError(RuntimeError):
    """Ошибка Telegram без адреса запроса: в адресе токен."""


def _call(token: str, method: str, **kwargs) -> None:
    try:
        request("POST", API.format(token=token, method=method), **kwargs)
    except requests.HTTPError as error:
        # Telegram объясняет причину в поле description, например
        # «Forbidden: bots can't send messages to bots» или «Bad Request: chat not found»
        try:
            reason = error.response.json().get("description", "")
        except ValueError:
            reason = ""
        # from None: исходное исключение с адресом (и токеном) не попадёт в трейсбек
        raise TelegramError(f"Telegram {method}: код {error.response.status_code}. {reason}") from None
    except requests.RequestException as error:
        raise TelegramError(f"Telegram {method}: сеть недоступна ({type(error).__name__})") from None


def send_message(token: str, chat_id: str, text: str, parse_mode: str | None = None) -> None:
    """parse_mode="HTML" — для сводки: жирные подписи и сворачиваемые детали.
    Такой текст уже укладывается в лимит (report.format_summary): обрезка здесь разорвала бы теги."""
    data = {"chat_id": chat_id, "text": text if parse_mode else text[:LIMIT], "disable_web_page_preview": "true"}
    if parse_mode:
        data["parse_mode"] = parse_mode
    _call(token, "sendMessage", data=data)
    log.info("telegram: отправлено сообщение, %d символов", len(text))


def send_photo(token: str, chat_id: str, path: Path, caption: str = "") -> None:
    with open(path, "rb") as f:
        _call(token, "sendPhoto", data={"chat_id": chat_id, "caption": caption[:1024]}, files={"photo": f})
    log.info("telegram: отправлена картинка %s", path.name)
