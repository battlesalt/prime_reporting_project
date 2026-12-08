"""Журнал: подробно в файл logs/prime.log, коротко на экран. Секреты вымарываются."""

import logging
from pathlib import Path


class MaskingFormatter(logging.Formatter):
    """Заменяет известные секреты на *** в готовой строке журнала — вместе с трейсбеком.

    Маскировать нужно именно готовую строку: текст исключения (а requests кладёт туда
    адрес запроса, у Telegram это /bot<токен>/sendMessage) добавляется к сообщению
    уже при форматировании, и фильтр по record.msg его не видит.
    """

    def __init__(self, fmt: str, secrets: list[str], datefmt: str | None = None):
        super().__init__(fmt, datefmt=datefmt)
        self.secrets = [s for s in secrets if s and len(s) >= 6]

    def format(self, record: logging.LogRecord) -> str:
        return mask(super().format(record), self.secrets)


def mask(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "***")
    return text


def password_from_dsn(dsn: str) -> str:
    """postgresql+psycopg://login:password@host/db -> password"""
    try:
        return dsn.split("://", 1)[1].split("@", 1)[0].split(":", 1)[1]
    except IndexError:
        return ""


def setup_logging(log_file: Path, secrets: list[str], level: int = logging.INFO) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    to_file = logging.FileHandler(log_file, encoding="utf-8")
    to_file.setFormatter(MaskingFormatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                                          secrets, datefmt="%Y-%m-%d %H:%M:%S"))
    to_screen = logging.StreamHandler()
    to_screen.setLevel(logging.WARNING)
    to_screen.setFormatter(MaskingFormatter("%(levelname)s %(message)s", secrets))

    logging.basicConfig(level=level, handlers=[to_file, to_screen], force=True)
    # urllib3 на уровне DEBUG пишет адрес каждого запроса — вместе с токеном Telegram.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("matplotlib").setLevel(logging.WARNING)
