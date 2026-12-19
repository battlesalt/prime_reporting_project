"""Локальное хранилище: SQLite в data/prime.sqlite.

Правила, без которых повторный запуск рано или поздно создаст дубли:

1. У каждой таблицы первичный ключ. Повторная запись того же дня заменяет строку.
2. Результаты одной даты отчёта пишутся одной транзакцией: либо всё, либо ничего.
   Если программа упадёт посередине, в базе не останется половины отчёта.
3. Отправленные сообщения отмечаются отдельно: повторный запуск их не дублирует.
"""

import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

SCHEMA = """
-- Дневные агрегаты из учебной базы. Строка есть — день загружен (даже если событий ноль).
create table if not exists raw_daily (
    day                  text primary key,
    payments_success     integer not null,
    payments_other       integer not null,
    revenue              real    not null,
    last_payment_at      text,
    subs_started         integer not null,
    subs_ended           integer not null,
    subs_ended_expensive integer,
    active_end           integer not null,
    dau                  integer,
    tickets_created      integer,
    loaded_at            text    not null
);
create table if not exists mau (
    day text primary key,
    mau integer not null
);
create table if not exists cancel_channels (
    day          text not null,
    channel      text not null,
    day_n        integer not null,
    base_per_day real    not null,
    primary key (day, channel)
);
create table if not exists fx_rates (
    on_date  text not null,
    currency text not null,
    cbr_date text not null,
    rate     real not null,
    primary key (on_date, currency)
);
-- Производственный календарь. source = api | fallback (по дням недели, если API не ответил).
create table if not exists calendar (
    day        text primary key,
    nonworking integer not null,
    source     text not null
);
-- Помесячные наборы СберИндекса. Файл каждый раз заменяется целиком: значения пересматриваются.
create table if not exists sberindex (
    dataset  text not null,
    month    text not null,
    category text not null,
    value    real not null,
    primary key (dataset, month, category)
);
create table if not exists metrics (
    report_date text not null,
    name        text not null,
    value       real,
    reliable    integer not null,
    primary key (report_date, name)
);
create table if not exists checks (
    report_date text not null,
    name        text not null,
    status      text not null,
    value       real,
    detail      text,
    primary key (report_date, name)
);
create table if not exists alerts (
    report_date text not null,
    rule        text not null,
    kind        text not null,
    value       real,
    baseline    real,
    score       real,
    message     text not null,
    primary key (report_date, rule)
);
create table if not exists factors (
    report_date text not null,
    step        text not null,
    value       real not null,
    primary key (report_date, step)
);
create table if not exists sent (
    report_date text not null,
    kind        text not null,
    sent_at     text not null,
    primary key (report_date, kind)
);
create table if not exists runs (
    id          integer primary key autoincrement,
    command     text not null,
    report_date text,
    started_at  text not null,
    finished_at text,
    status      text not null,
    detail      text
);
create table if not exists state (
    key   text primary key,
    value text not null
);
"""

RAW_COLUMNS = [
    "day", "payments_success", "payments_other", "revenue", "last_payment_at",
    "subs_started", "subs_ended", "subs_ended_expensive", "active_end", "dau", "tickets_created",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _none(value):
    """NaN и pandas.NA -> None, numpy-числа -> обычные. Иначе SQLite запишет NULL или байты."""
    if value is None or pd.isna(value):
        return None
    return value.item() if hasattr(value, "item") else value


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # --- дневные агрегаты из учебной базы ---

    def loaded_days(self, start: date, end: date) -> set[date]:
        rows = self.conn.execute(
            "select day from raw_daily where day between ? and ?", (start.isoformat(), end.isoformat())
        )
        return {date.fromisoformat(r[0]) for r in rows}

    def upsert_raw(self, frame: pd.DataFrame) -> None:
        rows = [
            tuple(_none(r[c]) if c != "day" else r[c].isoformat() for c in RAW_COLUMNS) + (_now(),)
            for _, r in frame.iterrows()
        ]
        placeholders = ", ".join("?" * (len(RAW_COLUMNS) + 1))
        with self.conn:
            self.conn.executemany(
                f"insert or replace into raw_daily ({', '.join(RAW_COLUMNS)}, loaded_at) values ({placeholders})",
                rows,
            )

    def raw(self, start: date, end: date) -> pd.DataFrame:
        frame = pd.read_sql(
            "select * from raw_daily where day between ? and ? order by day",
            self.conn, params=(start.isoformat(), end.isoformat()),
        )
        frame["day"] = frame["day"].map(date.fromisoformat)
        return frame.set_index("day")

    def get_mau(self, day: date) -> int | None:
        row = self.conn.execute("select mau from mau where day = ?", (day.isoformat(),)).fetchone()
        return None if row is None else row[0]

    def set_mau(self, day: date, value: int) -> None:
        with self.conn:
            self.conn.execute("insert or replace into mau (day, mau) values (?, ?)", (day.isoformat(), value))

    def cancel_channels(self, day: date) -> pd.DataFrame | None:
        frame = pd.read_sql("select channel, day_n, base_per_day from cancel_channels where day = ?",
                            self.conn, params=(day.isoformat(),))
        return None if frame.empty else frame

    def save_cancel_channels(self, day: date, frame: pd.DataFrame) -> None:
        with self.conn:
            self.conn.executemany(
                "insert or replace into cancel_channels (day, channel, day_n, base_per_day) values (?, ?, ?, ?)",
                [(day.isoformat(), r.channel, int(r.day_n), float(r.base_per_day)) for r in frame.itertuples()])

    # --- внешние данные ---

    def get_fx(self, on_date: date, currency: str) -> tuple[date, float] | None:
        row = self.conn.execute(
            "select cbr_date, rate from fx_rates where on_date = ? and currency = ?",
            (on_date.isoformat(), currency),
        ).fetchone()
        return None if row is None else (date.fromisoformat(row[0]), row[1])

    def save_fx(self, rates: pd.DataFrame) -> None:
        rows = [(r.on_date.isoformat(), r.currency, r.cbr_date.isoformat(), r.rate) for r in rates.itertuples()]
        with self.conn:
            self.conn.executemany(
                "insert or replace into fx_rates (on_date, currency, cbr_date, rate) values (?, ?, ?, ?)", rows
            )

    def calendar(self, start: date, end: date) -> dict[date, tuple[bool, str]]:
        rows = self.conn.execute(
            "select day, nonworking, source from calendar where day between ? and ?",
            (start.isoformat(), end.isoformat()),
        )
        return {date.fromisoformat(d): (bool(n), s) for d, n, s in rows}

    def save_calendar(self, days: dict[date, bool], source: str) -> None:
        rows = [(d.isoformat(), int(n), source) for d, n in days.items()]
        with self.conn:
            self.conn.executemany("insert or replace into calendar (day, nonworking, source) values (?, ?, ?)", rows)

    def save_sberindex(self, dataset: str, frame: pd.DataFrame) -> None:
        rows = [(dataset, r.month.isoformat(), r.category, float(r.value)) for r in frame.itertuples()]
        with self.conn:  # старая версия и новая — одной транзакцией
            self.conn.execute("delete from sberindex where dataset = ?", (dataset,))
            self.conn.executemany("insert into sberindex values (?, ?, ?, ?)", rows)

    def sberindex(self, dataset: str) -> pd.DataFrame:
        frame = pd.read_sql("select month, category, value from sberindex where dataset = ?",
                            self.conn, params=(dataset,))
        frame["month"] = frame["month"].map(date.fromisoformat)
        return frame

    # --- результаты отчёта ---

    def save_report(self, report_date: date, metrics: list[dict], checks: list[dict],
                    alerts: list[dict], factors: dict[str, float]) -> None:
        """Всё про одну дату отчёта — одной транзакцией. Старые строки этой даты заменяются."""
        key = report_date.isoformat()
        with self.conn:  # commit в конце блока, rollback при исключении
            for table in ("metrics", "checks", "alerts", "factors"):
                self.conn.execute(f"delete from {table} where report_date = ?", (key,))
            self.conn.executemany(
                "insert into metrics values (?, ?, ?, ?)",
                [(key, m["name"], _none(m["value"]), int(m["reliable"])) for m in metrics],
            )
            self.conn.executemany(
                "insert into checks values (?, ?, ?, ?, ?)",
                [(key, c["name"], c["status"], _none(c["value"]), c["detail"]) for c in checks],
            )
            self.conn.executemany(
                "insert into alerts values (?, ?, ?, ?, ?, ?, ?)",
                [(key, a["rule"], a["kind"], _none(a.get("value")), _none(a.get("baseline")),
                  _none(a.get("score")), a["message"]) for a in alerts],
            )
            self.conn.executemany(
                "insert into factors values (?, ?, ?)", [(key, step, value) for step, value in factors.items()]
            )

    def was_sent(self, report_date: date, kind: str) -> bool:
        row = self.conn.execute(
            "select 1 from sent where report_date = ? and kind = ?", (report_date.isoformat(), kind)
        ).fetchone()
        return row is not None

    def was_sent_ever(self, kind: str) -> bool:
        row = self.conn.execute("select 1 from sent where kind = ? limit 1", (kind,)).fetchone()
        return row is not None

    def mark_sent(self, report_date: date, kind: str) -> None:
        with self.conn:
            self.conn.execute(
                "insert or replace into sent values (?, ?, ?)", (report_date.isoformat(), kind, _now())
            )

    # --- журнал запусков и состояние replay ---

    def run_started(self, command: str, report_date: date | None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "insert into runs (command, report_date, started_at, status) values (?, ?, ?, 'running')",
                (command, report_date and report_date.isoformat(), _now()),
            )
        return cur.lastrowid

    def run_finished(self, run_id: int, status: str, detail: str = "", report_date: date | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "update runs set finished_at = ?, status = ?, detail = ?, "
                "report_date = coalesce(?, report_date) where id = ?",
                (_now(), status, detail, report_date and report_date.isoformat(), run_id),
            )

    def get_state(self, key: str) -> str | None:
        row = self.conn.execute("select value from state where key = ?", (key,)).fetchone()
        return None if row is None else row[0]

    def set_state(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute("insert or replace into state values (?, ?)", (key, value))
