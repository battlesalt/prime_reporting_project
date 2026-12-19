"""Данные для дашборда: только чтение готовых результатов из data/prime.sqlite.

Дашборд не обращается к учебной базе (требование задания): всё, что он показывает,
уже посчитали report / replay / backfill. Файл открывается в режиме read-only,
чтобы дашборд не мешал replay, который в это время может писать по расписанию.

Даты: в таблицах результатов ключ — дата отчёта. На графиках удобнее день,
который отчёт описывает, поэтому здесь добавляется колонка day = report_date − 1.
"""

import hmac
import os
import sqlite3
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise FileNotFoundError(f"Нет файла {db_path}: сначала запустите report, replay или backfill")
    return sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)


def _dates(frame: pd.DataFrame, column: str = "report_date") -> pd.DataFrame:
    frame[column] = frame[column].map(date.fromisoformat)
    frame["day"] = frame[column].map(lambda d: d - timedelta(days=1))
    return frame


def report_dates(conn) -> list[date]:
    rows = conn.execute("select distinct report_date from metrics order by report_date").fetchall()
    return [date.fromisoformat(r[0]) for r in rows]


def metrics(conn, start: date, end: date) -> pd.DataFrame:
    """Длинная таблица: дата отчёта, день, метрика, значение, достоверность."""
    frame = pd.read_sql(
        "select report_date, name, value, reliable from metrics where report_date between ? and ? "
        "order by report_date",
        conn, params=(start.isoformat(), end.isoformat()),
    )
    frame["reliable"] = frame["reliable"].eq(1)  # NULL не подтверждает достоверность
    return _dates(frame)


def metric_series(long: pd.DataFrame, name: str) -> pd.DataFrame:
    """Одна метрика по дням: day, value, reliable."""
    part = long[long["name"] == name][["day", "report_date", "value", "reliable"]]
    return part.sort_values("day").reset_index(drop=True)


def checks(conn, start: date, end: date) -> pd.DataFrame:
    frame = pd.read_sql(
        "select report_date, name, status, detail from checks where report_date between ? and ? "
        "order by report_date, name",
        conn, params=(start.isoformat(), end.isoformat()),
    )
    return _dates(frame)


def alerts(conn, start: date, end: date) -> pd.DataFrame:
    frame = pd.read_sql(
        "select report_date, rule, kind, value, baseline, score, message from alerts "
        "where report_date between ? and ? order by report_date desc",
        conn, params=(start.isoformat(), end.isoformat()),
    )
    return _dates(frame)


def factors(conn, report_date: date) -> dict[str, float]:
    rows = conn.execute("select step, value from factors where report_date = ?",
                        (report_date.isoformat(),)).fetchall()
    return dict(rows)


def fx(conn, currency: str, start: date, end: date) -> pd.DataFrame:
    frame = pd.read_sql(
        "select on_date, rate from fx_rates where currency = ? and on_date between ? and ? order by on_date",
        conn, params=(currency, start.isoformat(), end.isoformat()),
    )
    frame["on_date"] = frame["on_date"].map(date.fromisoformat)
    return frame


def sberindex(conn, dataset: str) -> pd.DataFrame:
    frame = pd.read_sql("select month, category, value from sberindex where dataset = ?",
                        conn, params=(dataset,))
    frame["month"] = frame["month"].map(date.fromisoformat)
    return frame


def report_text(out_dir: Path, report_date: date) -> str | None:
    """Текст сводки, который ушёл (или ушёл бы) в Telegram: pipeline сохраняет его в out/report_<дата>.txt."""
    path = out_dir / f"report_{report_date}.txt"
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


VERDICTS = {"🟢": "ok", "🟡": "warn", "🔴": "bad"}
DETAILS_MARK = "—— Детали ——"


def split_summary(text: str | None) -> dict | None:
    """Разобрать сохранённую сводку на шапку и детали — для плашки вверху дашборда.

    Шапка — та же, что ушла в Telegram: {'level': ok|warn|bad, 'title', 'lines': [(подпись, текст)], 'details'}.
    Старые отчёты без шапки (до её появления) — None: дашборд покажет запасной вердикт по базе.
    """
    if not text or DETAILS_MARK not in text:
        return None
    head, details = text.split(DETAILS_MARK, 1)
    rows = [r for r in head.strip().splitlines()]
    if not rows or rows[0][:1] not in VERDICTS:
        return None
    level = VERDICTS[rows[0][:1]]
    title = rows[0].split("—", 1)[-1].strip()
    lines = []
    for row in rows[1:]:
        if not row.strip():
            continue
        label, sep, rest = row.partition(": ")
        lines.append((label, rest) if sep and len(label) <= 30 else ("", row))
    return {"level": level, "title": title, "lines": lines, "details": details.strip()}


def fallback_verdict(checks: pd.DataFrame, alerts: pd.DataFrame, report_date: date) -> tuple[str, str]:
    """Вердикт для отчёта без сохранённой шапки: по тем же правилам, что report.verdict."""
    day_alerts = alerts[alerts["report_date"] == report_date] if not alerts.empty else alerts
    day_checks = checks[checks["report_date"] == report_date] if not checks.empty else checks
    if not day_alerts.empty and (day_alerts["kind"] == "business").any():
        return "bad", "нужно внимание"
    own = day_checks[~day_checks["name"].str.startswith("external_")] if not day_checks.empty else day_checks
    if not own.empty and own["status"].isin(["fail", "warn"]).any():
        return "warn", "данные неполные"
    return "ok", "всё в норме"


def next_replay_date(conn, replay_start: date) -> date:
    """Какую дату отчёта возьмёт следующий replay. Та же логика, что replay.next_report_date, но только чтение."""
    row = conn.execute("select value from state where key = 'replay_last_done'").fetchone()
    return replay_start if row is None else date.fromisoformat(row[0]) + timedelta(days=1)


def runs(conn, limit: int = 50) -> pd.DataFrame:
    return pd.read_sql(
        "select started_at, finished_at, command, report_date, status, coalesce(detail, '') as detail "
        "from runs order by id desc limit ?",
        conn, params=(limit,),
    )


def kpi(long: pd.DataFrame, report_date: date, name: str, compare_days: int = 7) -> tuple:
    """(значение, значение неделей раньше, достоверно ли) для плитки на дашборде.

    Значение для сравнения возвращается только при достоверности обеих дат.
    """
    def get(d):
        row = long[(long["report_date"] == d) & (long["name"] == name)]
        if row.empty or pd.isna(row["value"].iloc[0]):
            return None, False
        flag = row["reliable"].iloc[0]
        return float(row["value"].iloc[0]), bool(flag) if pd.notna(flag) else False

    value, reliable = get(report_date)
    before, before_reliable = get(report_date - timedelta(days=compare_days))
    if not reliable or not before_reliable:
        before = None
    return value, before, reliable


def key_ok(entered: str, expected: str) -> bool:
    """Ключ для пересчёта. Пустой ожидаемый ключ — кнопка выключена. compare_digest: сравнение без подсказки по времени."""
    return bool(expected) and hmac.compare_digest(entered.encode(), expected.encode())


def run_report(root: Path, report_date: date, timeout: int = 300) -> tuple[bool, str]:
    """Пересчитать отчёт за дату — ровно то же, что `uv run prime report --date ... --no-send`.

    Запускается отдельным процессом через CLI, а не вызовом pipeline из дашборда: так запуск попадает
    в журнал runs и logs/prime.log, ждёт общую блокировку с replay и не держит соединения дашборда.
    В Telegram ничего не отправляется.
    """
    command = [sys.executable, "-m", "prime.cli", "report", "--date", report_date.isoformat(), "--no-send"]
    # PRIME_LOCK_WAIT: если идёт replay — не ждём минуту, а сразу говорим.
    # PYTHONIOENCODING: на Windows дочерний Python печатает в кодировке консоли (cp1251), и чтение как UTF-8
    # молча теряет весь вывод. Заставляем его писать в UTF-8, а нечитаемые символы заменяем, а не падаем.
    env = {**os.environ, "PRIME_LOCK_WAIT": "5", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    try:
        done = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"Расчёт не уложился в {timeout // 60} мин. Подробности — в logs/prime.log."
    output = (done.stdout or "").strip()
    if done.returncode == 0:
        return True, output
    # Текст ошибки — то, что CLI сам печатает пользователю; трейсбек остаётся в logs/prime.log
    message = output.splitlines()[-1:] or ["см. logs/prime.log"]
    return False, f"Расчёт не выполнен (код {done.returncode}): {message[0]}"
