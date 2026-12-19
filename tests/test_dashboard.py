"""Дашборд: данные и запуск app.py целиком с заглушкой вместо Streamlit.

Заглушка записывает, что дашборд вывел. Так проверяется весь код страницы
(все вкладки, графики, таблицы) без браузера и без установленного Streamlit.
"""

import runpy
import sqlite3
import sys
import types
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from prime import dashboard_data as dd
from prime import factors, pipeline

APP = Path(__file__).resolve().parents[1] / "dashboard" / "app.py"


class Stop(Exception):
    pass


def fake_streamlit(shown: list, period=None):
    st = types.ModuleType("streamlit")

    @contextmanager
    def block(*args, **kwargs):
        yield

    def record(kind):
        return lambda *args, **kwargs: shown.append((kind, args[0] if args else None))

    def cache_data(*args, **kwargs):
        return (lambda f: f) if not args or not callable(args[0]) else args[0]

    def stop():
        raise Stop

    st.set_page_config = lambda **kwargs: None
    st.cache_data = cache_data
    st.stop = stop
    for kind in ("title", "info", "caption", "success", "metric", "dataframe", "text", "write"):
        setattr(st, kind, record(kind))
    st.pyplot = lambda fig, **kwargs: shown.append(("pyplot", fig.axes[0].get_title(loc="left") or "chart"))
    st.date_input = lambda label, value=None, **kwargs: value if period is None else period
    st.selectbox = lambda label, options, **kwargs: options[0]
    st.radio = lambda label, options, **kwargs: options[0]
    st.button = lambda label, **kwargs: False
    st.text_input = lambda label, **kwargs: ""
    st.error = record("error")
    st.spinner = block
    st.columns = lambda n: [block() for _ in range(n)]
    st.tabs = lambda names: [block() for _ in names]
    st.expander = lambda label, **kwargs: (shown.append(("expander", label)), block())[1]
    return st


@pytest.fixture
def filled(env):
    settings, store = env
    day = date(2026, 8, 1)
    while day <= date(2026, 8, 31):
        pipeline.build(settings, store, day)
        day += timedelta(days=1)
    return settings, store


def run_app(monkeypatch, settings, period=None) -> list:
    shown = []
    monkeypatch.setitem(sys.modules, "streamlit", fake_streamlit(shown, period=period))
    monkeypatch.setenv("PRIME_DB_PATH", str(settings.db_path))
    try:
        runpy.run_path(str(APP), run_name="__main__")
    except Stop:
        pass
    return shown


def test_dashboard_data(filled):
    settings, _ = filled
    with closing(dd.connect(settings.db_path)) as conn:
        dates = dd.report_dates(conn)
        long = dd.metrics(conn, dates[0], dates[-1])
        alerts = dd.alerts(conn, dates[0], dates[-1])
    assert dates[0] == date(2026, 8, 1) and dates[-1] == date(2026, 8, 31)
    series = dd.metric_series(long, "cancellations_day")
    assert (series["day"] == series["report_date"] - timedelta(days=1)).all()  # день = дата отчёта − 1
    assert date(2026, 8, 22) in set(alerts[alerts["rule"] == "cancellations_spike"]["day"])


def test_dashboard_is_read_only(filled):
    settings, _ = filled
    with closing(dd.connect(settings.db_path)) as conn:
        with pytest.raises(Exception, match="readonly"):
            conn.execute("delete from metrics")


def test_app_renders_all_tabs(filled, monkeypatch):
    settings, _ = filled
    shown = run_app(monkeypatch, settings)
    charts = [what for kind, what in shown if kind == "pyplot"]
    assert "Отмены за день" in charts and "Выручка за день" in charts
    assert sum(kind == "metric" for kind, _ in shown) == 4                 # четыре плитки
    assert any(kind == "expander" and "Всплеск отмен" in what for kind, what in shown)
    assert any(kind == "dataframe" for kind, _ in shown)                    # таблицы проверок и запусков


def test_app_without_data(env, monkeypatch, tmp_path):
    settings, _ = env
    import dataclasses
    empty = dataclasses.replace(settings, db_path=tmp_path / "nothing.sqlite")
    shown = run_app(monkeypatch, empty)
    assert shown and shown[-1][0] == "info"                                 # подсказка запустить backfill


def test_kpi_requires_reliable_current_and_previous():
    selected = date(2026, 8, 15)
    for previous_flag, current_flag, expected in (
        (True, True, (120.0, 100.0, True)),
        (False, True, (120.0, None, True)),
        (True, False, (120.0, None, False)),
        (None, True, (120.0, None, True)),
        (True, None, (120.0, None, False)),
    ):
        long = pd.DataFrame({
            "report_date": [selected - timedelta(days=7), selected],
            "name": ["revenue_7d"] * 2,
            "value": [100.0, 120.0],
            "reliable": [previous_flag, current_flag],
        })
        assert dd.kpi(long, selected, "revenue_7d") == expected


def test_metrics_null_reliability_is_false():
    day = date(2026, 8, 15)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("create table metrics (report_date text, name text, value real, reliable integer)")
        conn.executemany("insert into metrics values (?, ?, ?, ?)", [
            (day.isoformat(), "unknown", 100, None),
            (day.isoformat(), "valid", 110, 1),
            (day.isoformat(), "invalid", 120, 0),
        ])
        result = dd.metrics(conn, day, day).set_index("name")["reliable"]
        assert result.to_dict() == {"unknown": False, "valid": True, "invalid": False}


def test_app_kpi_comparison_outside_selected_period(filled, monkeypatch):
    settings, _ = filled
    with closing(dd.connect(settings.db_path)) as conn:
        selected = dd.report_dates(conn)[-1]

    kpi_frames, trend_frames = [], []
    original_kpi, original_series = dd.kpi, dd.metric_series

    def track_kpi(long, *args, **kwargs):
        kpi_frames.append(long)
        return original_kpi(long, *args, **kwargs)

    def track_series(long, *args, **kwargs):
        trend_frames.append(long)
        return original_series(long, *args, **kwargs)

    monkeypatch.setattr(dd, "kpi", track_kpi)
    monkeypatch.setattr(dd, "metric_series", track_series)
    run_app(monkeypatch, settings, period=(selected, selected))

    assert len(kpi_frames) == 4
    assert all(selected - timedelta(days=7) in set(frame["report_date"]) for frame in kpi_frames)
    assert trend_frames
    assert all(set(frame["report_date"]) == {selected} for frame in trend_frames)


def test_factors_zero_active_subscriptions():
    class AllDaysOk(dict):
        """Все дни прошли проверки качества: тест про ноль подписок, а не про данные."""

        def __contains__(self, day):
            return True

        def __getitem__(self, day):
            return {"payments": (True, []), "subscriptions": (True, [])}

    class SampleContext:
        day = date(2026, 8, 15)
        quality = AllDaysOk()

        def __init__(self, active_current, active_previous):
            self.active_current = active_current
            self.active_previous = active_previous

        def week(self, day=None):
            day = self.day if day is None else day
            return [day - timedelta(days=i) for i in range(7)]

        def value(self, name, day):
            if name == "active_end":
                return self.active_current if day > self.day - timedelta(days=7) else self.active_previous
            return {"payments_success": 2, "revenue": 100}[name]

    assert factors.decompose(SampleContext(0, 10)) == {}
    assert factors.decompose(SampleContext(10, 0)) == {}

    result = factors.decompose(SampleContext(12, 10))
    assert result
    assert sum(result[key] for key in ("active", "frequency", "price")) == pytest.approx(
        result["revenue_curr"] - result["revenue_prev"]
    )


def test_summary_text_and_next_replay_date(tmp_path):
    """Вкладка «Сводка» и дата следующего replay: без снимка данных, на пустой SQLite."""
    (tmp_path / "report_2026-08-24.txt").write_text("Сводка на 24.08\n", encoding="utf-8")
    assert dd.report_text(tmp_path, date(2026, 8, 24)) == "Сводка на 24.08"
    assert dd.report_text(tmp_path, date(2026, 8, 25)) is None

    db = tmp_path / "prime.sqlite"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("create table state (key text primary key, value text not null)")
        conn.commit()
    with closing(dd.connect(db)) as conn:
        assert dd.next_replay_date(conn, date(2026, 3, 1)) == date(2026, 3, 1)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("insert into state values ('replay_last_done', '2026-08-24')")
        conn.commit()
    with closing(dd.connect(db)) as conn:
        assert dd.next_replay_date(conn, date(2026, 3, 1)) == date(2026, 8, 25)


def test_dashboard_key():
    assert dd.key_ok("s3cret-key", "s3cret-key")
    assert not dd.key_ok("wrong", "s3cret-key")
    assert not dd.key_ok("", "")  # ключ не задан — кнопка выключена, пустой ввод не проходит


def test_run_report_reports_cli_errors_and_respects_lock(tmp_path, monkeypatch):
    """Кнопка запускает настоящий CLI. Без учебной базы проверяем два исхода, которые не ходят в сеть:
    дата после конца данных и занятая блокировка (идёт replay)."""
    from filelock import FileLock

    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PRIME_CONFIG", str(root / "config.toml"))
    monkeypatch.setenv("PRIME_DB_PATH", str(tmp_path / "prime.sqlite"))
    monkeypatch.setenv("PRIME_OFFLINE", "1")

    ok, message = dd.run_report(root, date(2026, 12, 1))
    assert not ok and "данные заканчиваются" in message

    with FileLock(str(tmp_path / "prime.lock")):
        ok, message = dd.run_report(root, date(2026, 8, 24))
    assert not ok and "ещё идёт" in message


def test_split_summary_and_fallback_verdict():
    text = ("🔴 ПРАЙМ · 23.08.2026 — нужно внимание\nДанные за сб 22.08 · проверки данных 10/10\n\n"
            "Что случилось: Всплеск отмен подписок — 13 970 отмен.\nЗа счёт чего: partner_telecom — 97%.\n\n"
            "Выручка за неделю: 14,1 млн ₽\n\nЧто делать: Проверьте причины отмен.\n\n—— Детали ——\nполный отчёт")
    parsed = dd.split_summary(text)
    assert parsed["level"] == "bad" and parsed["title"] == "нужно внимание"
    assert ("За счёт чего", "partner_telecom — 97%.") in parsed["lines"]
    assert parsed["details"] == "полный отчёт"
    assert dd.split_summary("📊 ПРАЙМ · отчёт без шапки") is None      # старые отчёты

    d = date(2026, 8, 15)
    checks = pd.DataFrame({"report_date": [d, d], "name": ["external_fx", "payments_present"], "status": ["fail", "ok"]})
    no_alerts = pd.DataFrame({"report_date": [], "kind": []})
    assert dd.fallback_verdict(checks, no_alerts, d) == ("ok", "всё в норме")   # курс ЦБ — не наши данные
    checks.loc[1, "status"] = "fail"
    assert dd.fallback_verdict(checks, no_alerts, d) == ("warn", "данные неполные")
    alerts = pd.DataFrame({"report_date": [d], "kind": ["business"]})
    assert dd.fallback_verdict(checks, alerts, d) == ("bad", "нужно внимание")
