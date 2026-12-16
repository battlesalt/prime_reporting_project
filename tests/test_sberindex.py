from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from prime import extract, pipeline
from prime.sources import sberindex

SAMPLE = Path(__file__).parent / "data" / "consumper-spending-index-sa.csv"


@pytest.fixture
def fake_download(monkeypatch):
    """Подменяем сеть присланным файлом и считаем, сколько раз «скачивали»."""
    calls = []

    def fake_get(url, params=None):
        calls.append(url)
        return SAMPLE.read_bytes()

    monkeypatch.setattr(sberindex, "get", fake_get)
    return calls


def test_parse_file(fake_download):
    frame = sberindex.download("consumper-spending-index-sa")
    assert list(frame.columns) == ["month", "category", "value"]  # BOM не прилип к имени колонки
    assert frame["month"].min() == date(2018, 12, 1)
    assert set(frame["category"]) >= {"Всего", "Услуги"}


def test_no_future_data(fake_download):
    frame = sberindex.download("consumper-spending-index-sa")
    # Отчёт за 23.08.2026: июль закончился 31.07, +45 дней = 14.09 — ещё не опубликован. Последний — июнь.
    result = sberindex.as_of(frame, date(2026, 8, 23), 45, ["Всего", "Услуги"])
    assert result["month"] == date(2026, 6, 1)
    value, mom, yoy = result["values"]["Всего"]
    assert value == 129.73
    assert mom == pytest.approx(129.73 / 129.66 - 1)
    assert yoy == pytest.approx(129.73 / 122.16 - 1)


def test_refresh_once_a_week(env, fake_download):
    settings, store = env
    first = extract.ensure_sberindex(store, settings, date(2026, 8, 23))
    second = extract.ensure_sberindex(store, settings, date(2026, 8, 24))
    assert (first["status"], second["status"]) == ("fresh", "cache")
    assert len(fake_download) == 1                      # второй запуск в ту же неделю не качает

    week_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec="seconds")
    store.set_state("sberindex:consumper-spending-index-sa:loaded_at", week_ago)
    third = extract.ensure_sberindex(store, settings, date(2026, 8, 25))
    assert third["status"] == "fresh" and len(fake_download) == 2


def test_site_down_uses_cache_and_report_still_built(env, fake_download, monkeypatch):
    settings, store = env
    extract.ensure_sberindex(store, settings, date(2026, 8, 23))      # копия есть
    store.set_state("sberindex:consumper-spending-index-sa:loaded_at", "2026-01-01T00:00:00+00:00")

    def down(url, params=None):
        raise ConnectionError("сайт недоступен")

    monkeypatch.setattr(sberindex, "get", down)
    built = pipeline.build(settings, store, date(2026, 8, 23))
    assert "СберИндекс (июн 2026" in built["text"]                 # отчёт построен по копии
    assert built["sber_chart"].exists()                             # и график тоже
    detail = store.conn.execute(
        "select status, detail from checks where report_date = '2026-08-23' and name = 'external_sberindex'").fetchone()
    assert detail[0] == "warn" and "копия" in detail[1]


def test_no_file_no_cache(env, monkeypatch):
    settings, store = env

    def down(url, params=None):
        raise ConnectionError("сайт недоступен")

    monkeypatch.setattr(sberindex, "get", down)
    built = pipeline.build(settings, store, date(2026, 8, 23))
    assert "данные СберИндекса получить не удалось" in built["text"]
    assert built["sber_chart"] is None                              # нет данных — нет графика


def test_failed_download_not_retried_within_a_day(env, monkeypatch):
    settings, store = env
    calls = []

    def down(url, params=None):
        calls.append(url)
        raise ConnectionError("сайт недоступен")

    monkeypatch.setattr(sberindex, "get", down)
    extract.ensure_sberindex(store, settings, date(2026, 8, 23))
    extract.ensure_sberindex(store, settings, date(2026, 8, 24))
    assert len(calls) == 1
