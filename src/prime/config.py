"""Настройки: обычные — в config.toml, секреты — в .env.

В коде нет ни паролей, ни порогов: пороги лежат в config.toml, чтобы их можно было
обсуждать и менять без правки кода, а секреты — в .env, который не попадает в git.
"""

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    root: Path
    timezone: str
    replay_start: date
    last_data_day: date
    source: str
    schema: str
    snapshot_dir: Path
    lookback_days: int
    mau: bool
    checks: dict
    alerts: dict
    currencies: tuple[str, ...]
    calendar_country: str
    sberindex: dict
    chat_id: str
    offline: bool
    db_path: Path
    log_file: Path
    out_dir: Path
    # Шапка сводки для руководителя: ссылка на дашборд, действие при проблеме с данными
    summary: dict = field(default_factory=dict)
    # repr=False: секреты не печатаются, даже если записать в журнал настройки целиком
    dsn: str = field(repr=False, default="")
    telegram_token: str = field(repr=False, default="")
    # Ключ для кнопки «Посчитать отчёт» в дашборде. Пусто — кнопки нет.
    dashboard_key: str = field(repr=False, default="")

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_settings(root: Path = ROOT) -> Settings:
    load_dotenv(root / ".env")
    config_path = Path(os.getenv("PRIME_CONFIG", root / "config.toml"))
    with open(config_path, "rb") as f:
        cfg = tomllib.load(f)

    schema = cfg["data"]["schema"]
    # Имя схемы подставляется в SQL как идентификатор, а не как параметр,
    # поэтому пропускаем только буквы, цифры и подчёркивание.
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
        raise ValueError(f"Недопустимое имя схемы: {schema!r}")

    return Settings(
        root=root,
        timezone=cfg["report"]["timezone"],
        replay_start=date.fromisoformat(os.getenv("PRIME_REPLAY_START") or cfg["report"]["replay_start"]),
        last_data_day=date.fromisoformat(cfg["report"]["last_data_day"]),
        source=cfg["data"]["source"],
        schema=schema,
        snapshot_dir=root / cfg["data"]["snapshot_dir"],
        lookback_days=int(cfg["data"]["lookback_days"]),
        mau=bool(cfg["data"].get("mau", True)),
        checks=cfg["checks"],
        alerts=cfg["alerts"],
        currencies=tuple(cfg["external"]["currencies"]),
        calendar_country=cfg["external"]["calendar_country"],
        sberindex=cfg["external"].get("sberindex", {}),
        chat_id=str(cfg["telegram"].get("chat_id", "")),
        offline=os.getenv("PRIME_OFFLINE") == "1",
        db_path=root / os.getenv("PRIME_DB_PATH", "data/prime.sqlite"),
        log_file=root / "logs" / "prime.log",
        out_dir=root / "out",
        summary=cfg.get("summary", {}),
        dsn=os.getenv("PRIME_DSN", ""),
        telegram_token=os.getenv("TELEGRAM_TOKEN", ""),
        dashboard_key=os.getenv("PRIME_DASHBOARD_KEY", ""),
    )


def get_engine(settings: Settings | None = None):
    """Движок SQLAlchemy к базе ПРАЙМ.

    Без аргумента работает как в шаблоне курса: ищет .env вверх от текущей папки,
    поэтому get_engine() вызывается и из корня проекта, и из notebooks/.
    sqlalchemy импортируется здесь, а не наверху: режим snapshot работает и без драйвера базы.
    """
    from dotenv import find_dotenv
    from sqlalchemy import create_engine

    if settings is not None:
        dsn = settings.dsn
    else:
        load_dotenv(find_dotenv(usecwd=True))
        dsn = os.environ.get("PRIME_DSN", "")
    if not dsn:
        raise RuntimeError(
            "Не найдена переменная PRIME_DSN. Скопируйте .env.example в .env и впишите строку, "
            "которую выдал бот курса по команде /db."
        )
    return create_engine(dsn)
