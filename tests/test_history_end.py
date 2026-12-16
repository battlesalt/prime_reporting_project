"""Отчёт за дату после конца истории учебной базы: отказ вместо «отчёта» из одних нулей."""

from datetime import timedelta
from pathlib import Path

import pytest

from prime import config, pipeline

ROOT = Path(__file__).resolve().parents[1]


def test_report_after_end_of_history_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIME_CONFIG", str(ROOT / "config.toml"))
    settings = config.load_settings(root=tmp_path)
    last_report = settings.last_data_day + timedelta(days=1)   # за 31.08 данные за 30.08 ещё есть
    with pytest.raises(pipeline.NoDataForDate, match="заканчиваются"):
        pipeline.build(settings, None, last_report + timedelta(days=1))
