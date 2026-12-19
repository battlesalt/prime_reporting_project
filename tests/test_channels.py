"""Всплеск отмен по каналам: SQL-запрос, разбор и попадание в алёрт и шапку сводки.

Учебной базы в тестах нет, поэтому запрос prime_db.CANCEL_CHANNELS гоняем на SQLite с теми же
таблицами (схема prime подключена через ATTACH). Сценарий как 22.08.2026: обычно ~10 отмен в день,
в день всплеска — 200, почти все из partner_telecom; у части клиентов канал не записан.
"""

import sqlite3
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, event

from prime import channels, pipeline
from prime.anomalies import Findings
from prime.sources import prime_db
from prime.store import Store

pytestmark = pytest.mark.filterwarnings("ignore:The default datetime adapter:DeprecationWarning")

DAY = date(2026, 8, 22)
UTC = timezone.utc


@pytest.fixture
def engine(tmp_path):
    path = tmp_path / "prime.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            create table clients (client_id text primary key, acquisition_channel text);
            create table subscriptions (subscription_id integer primary key, owner_client_id text, ended_at text);
        """)
        clients = [("c_tel", "partner_telecom"), ("c_org", "organic"), ("c_none", None)]
        conn.executemany("insert into clients values (?, ?)", clients)
        rows = []
        # 28 дней до дня всплеска: по 6 organic, 3 partner_telecom, 1 без канала в день
        for back in range(1, 29):
            d = datetime.combine(DAY - timedelta(days=back), datetime.min.time(), UTC) + timedelta(hours=12)
            rows += [("c_org", d)] * 6 + [("c_tel", d)] * 3 + [("c_none", d)]
        # день всплеска: 185 partner_telecom, 7 organic, 8 без канала; и отмена владельца, которого нет в clients
        d = datetime.combine(DAY, datetime.min.time(), UTC) + timedelta(hours=9)
        rows += [("c_tel", d)] * 185 + [("c_org", d)] * 7 + [("c_none", d)] * 8 + [("ghost", d)]
        # следующий день не должен попасть в счёт
        rows += [("c_tel", d + timedelta(days=1))] * 50
        conn.executemany("insert into subscriptions (owner_client_id, ended_at) values (?, ?)",
                         [(c, t.isoformat(" ")) for c, t in rows])
    engine = create_engine("sqlite://")

    @event.listens_for(engine, "connect")
    def attach(dbapi_conn, _):
        dbapi_conn.execute(f"attach database '{path}' as prime")

    return engine


def settings(tmp_path):
    return SimpleNamespace(timezone="UTC", tz=UTC, schema="prime", source="db", alerts={"channel_base_days": 28})


def test_sql_counts_day_and_base_per_channel(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(prime_db, "get_engine", lambda s: engine)
    frame = prime_db.load_cancel_channels(settings(tmp_path), DAY, 28).set_index("channel")
    assert frame.loc["partner_telecom", "day_n"] == 185
    assert frame.loc["partner_telecom", "base_per_day"] == pytest.approx(3)
    assert frame.loc["organic", "base_per_day"] == pytest.approx(6)
    # без канала: 8 записанных пустым каналом + 1 владелец, которого нет в clients
    assert frame.loc["без канала", "day_n"] == 9
    assert frame["day_n"].sum() == 201          # сумма по каналам сходится с числом отмен дня


def test_explain_picks_channel_by_extra_cancellations_not_by_share():
    # organic крупнее в обычный день, но прирост дал partner_telecom
    frame = pd.DataFrame({"channel": ["organic", "partner_telecom", "без канала"],
                          "day_n": [400, 300, 20], "base_per_day": [390.0, 10.0, 5.0]})
    result = channels.explain(frame)
    assert result["top"] == "partner_telecom"
    assert result["why"].startswith("partner_telecom — 300 из 720 отмен (42%), обычно ~10 в день")
    assert "без канала — 20" in result["why"]
    assert any(line.startswith("• без канала: 20") for line in result["lines"])
    assert result["lines"][-1] == "Основной прирост — канал partner_telecom."


def test_explain_nothing_to_say():
    assert channels.explain(None) is None
    assert channels.explain(pd.DataFrame({"channel": ["organic"], "day_n": [0], "base_per_day": [3.0]})) is None


def test_pipeline_adds_channel_to_alert_and_summary_and_caches(engine, tmp_path, monkeypatch):
    calls, original = [], prime_db.load_cancel_channels

    def load(settings_, day, base_days):
        calls.append(day)
        return original(settings_, day, base_days)

    monkeypatch.setattr(prime_db, "get_engine", lambda s: engine)
    monkeypatch.setattr("prime.extract._source", lambda s: SimpleNamespace(load_cancel_channels=load))
    store = Store(tmp_path / "local.sqlite")

    def found():
        return Findings(alerts=[{"rule": "cancellations_spike", "message": "⚠️ Всплеск отмен подписок"}],
                        incidents=[{"rule": "cancellations_spike", "new": True}])

    first = found()
    pipeline.explain_cancellations(store, settings(tmp_path), DAY, first)
    assert "Основной прирост — канал partner_telecom." in first.alerts[0]["message"]
    assert first.incidents[0]["why"].startswith("partner_telecom — 185 из 201 отмен")

    pipeline.explain_cancellations(store, settings(tmp_path), DAY, found())
    assert calls == [DAY]                       # повторный отчёт за тот же день в базу не ходит
    store.close()


def test_no_query_on_days_without_cancellation_incident(tmp_path, monkeypatch):
    monkeypatch.setattr("prime.extract._source", lambda s: pytest.fail("в обычный день в базу не ходим"))
    store = Store(tmp_path / "local.sqlite")
    quiet = Findings(incidents=[{"rule": "revenue_drop", "new": True}])
    pipeline.explain_cancellations(store, settings(tmp_path), DAY, quiet)
    assert "why" not in quiet.incidents[0]
    store.close()


def test_report_survives_failed_channel_query(tmp_path, monkeypatch):
    def broken(*args):
        raise ConnectionError("база недоступна")

    monkeypatch.setattr("prime.extract._source", lambda s: SimpleNamespace(load_cancel_channels=broken))
    store = Store(tmp_path / "local.sqlite")
    spike = Findings(alerts=[{"rule": "cancellations_spike", "message": "⚠️ Всплеск"}],
                     incidents=[{"rule": "cancellations_spike", "new": True}])
    pipeline.explain_cancellations(store, settings(tmp_path), DAY, spike)
    assert spike.alerts[0]["message"] == "⚠️ Всплеск" and "why" not in spike.incidents[0]
    store.close()
