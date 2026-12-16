"""Правила, инциденты, усиление и жизненный цикл проблем с данными.

Тесты работают на синтетических дневных агрегатах: ни снимок Л9, ни учебная база не нужны.
Фон — спокойные дни с небольшим шумом; в нужные дни вносится событие, и проверяется,
что именно система сообщает и когда молчит.
"""

from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from prime import config
from prime.anomalies import analyze
from prime.context import Context

ROOT = Path(__file__).resolve().parents[1]
START = date(2026, 1, 5)
D0 = START + timedelta(days=80)   # день события


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIME_CONFIG", str(ROOT / "config.toml"))
    return config.load_settings(root=tmp_path)  # .env в tmp_path нет: настоящие секреты не читаются


def calm_raw(settings, days: int = 120, seed: int = 1) -> pd.DataFrame:
    """Спокойная история: платежи, подписки и активность с небольшим случайным шумом."""
    rng = np.random.default_rng(seed)
    index = [START + timedelta(days=i) for i in range(days)]
    n = len(index)
    payments = (6000 * (1 + rng.normal(0, 0.02, n))).round()
    last_payment = [datetime(d.year, d.month, d.day, 23, 30, tzinfo=settings.tz).isoformat() for d in index]
    return pd.DataFrame({
        "payments_success": payments,
        "payments_other": (payments * 0.045).round(),
        "revenue": payments * 325 * (1 + rng.normal(0, 0.005, n)),
        "subs_started": (2500 * (1 + rng.normal(0, 0.03, n))).round(),
        "subs_ended": (250 * (1 + rng.normal(0, 0.06, n))).round(),
        "dau": (15000 * (1 + rng.normal(0, 0.02, n))).round(),
        "last_payment_at": last_payment,
    }, index=index)


def run(settings, raw: pd.DataFrame, day: date):
    """Отчёт за день `day` с чистого листа: известно только то, что было до конца этого дня."""
    ctx = Context(settings=settings, report_date=day + timedelta(days=1), day=day, raw=raw.loc[:day],
                  nonworking={}, calendar_source="api", fx={}, mau=None)
    return analyze(ctx)


def rules(found) -> set[str]:
    return {a["rule"] for a in found.alerts}


def test_quiet_history_has_no_alerts(settings):
    raw = calm_raw(settings)
    for i in range(60, 120):
        found = run(settings, raw, START + timedelta(days=i))
        assert not found.alerts and not found.notes, START + timedelta(days=i)


@pytest.mark.parametrize("rule, change", [
    ("revenue_drop", {"payments_success": 0.75, "payments_other": 0.75, "revenue": 0.75}),
    ("avg_payment_shift", {"revenue": 1.2}),
    ("failed_payments_up", {"payments_other": 3.0}),
    ("dau_drop", {"dau": 0.7}),
    ("cancellations_spike", {"subs_ended": 6.0}),
])
def test_each_rule_catches_its_event_and_only_it(settings, rule, change):
    raw = calm_raw(settings)
    for column, factor in change.items():
        raw.loc[D0, column] = raw.loc[D0, column] * factor
    found = run(settings, raw, D0)
    assert rules(found) == {rule}
    assert all(a["kind"] == "business" for a in found.alerts)


def test_one_event_one_alert_then_ongoing_note(settings):
    raw = calm_raw(settings)
    raw.loc[D0, "subs_ended"] = 14000
    raw.loc[D0 + timedelta(days=1), "subs_ended"] = 14200
    first = run(settings, raw, D0)
    second = run(settings, raw, D0 + timedelta(days=1))   # запуск без первого: от порядка запусков не зависит
    third = run(settings, raw, D0 + timedelta(days=2))
    assert rules(first) == {"cancellations_spike"} and not first.notes
    assert not second.alerts
    assert second.notes == [f"Всплеск отмен подписок: продолжается с {D0:%d.%m} (2-й день)"]
    assert not third.alerts and not third.notes            # событие кончилось: тишина


def test_worse_event_inside_open_incident_is_reported(settings):
    raw = calm_raw(settings)
    for offset, value in {0: 5000, 1: 6000, 2: 14000, 3: 15000, 4: 40000}.items():
        raw.loc[D0 + timedelta(days=offset), "subs_ended"] = value
    results = [run(settings, raw, D0 + timedelta(days=k)) for k in range(5)]
    sent = [bool(r.alerts) for r in results]
    assert sent == [True, False, True, False, True]        # начало и два усиления, остальное — «продолжается»
    assert "усиление" not in results[0].alerts[0]["message"]
    assert "усиление" in results[2].alerts[0]["message"]
    assert "усиление" in results[4].alerts[0]["message"]
    assert results[1].notes and results[3].notes


def test_new_incident_after_quiet_week(settings):
    raw = calm_raw(settings)
    raw.loc[D0, "subs_ended"] = 14000
    later = D0 + timedelta(days=9)                          # пауза больше cooldown_days: это уже новое событие
    raw.loc[later, "subs_ended"] = 14000
    found = run(settings, raw, later)
    assert rules(found) == {"cancellations_spike"}
    assert "усиление" not in found.alerts[0]["message"]


def test_data_problem_lifecycle(settings):
    raw = calm_raw(settings)
    gap = [D0 + timedelta(days=k) for k in range(3)]
    for d in gap:
        raw.loc[d, ["payments_success", "payments_other", "revenue"]] = 0
        raw.loc[d, "last_payment_at"] = None
    day1, day2, day3, day4, day5 = (run(settings, raw, D0 + timedelta(days=k)) for k in range(5))

    assert rules(day1) == {"data_quality"} and day1.alerts[0]["kind"] == "data"
    assert "платежей за день нет" in day1.alerts[0]["message"]
    assert not day2.alerts
    assert day2.notes == [f"Проблема с данными (платежи): продолжается с {D0:%d.%m} (2-й день)"]
    assert rules(day3) == {"data_quality"} and "3-й день" in day3.alerts[0]["message"]   # напоминание
    assert rules(day4) == {"data_recovered"} and day4.alerts[0]["kind"] == "info"
    assert "восстановлены" in day4.alerts[0]["message"] and day4.notes
    assert not day5.alerts and not day5.notes
    # пока данные плохие, бизнес-правило по выручке не вычисляется: «выручка упала до нуля» не звучит
    assert "revenue_drop" not in rules(day1) | rules(day2) | rules(day3)

