"""Тесты на снимке из практикума Л9: положите payments.csv и subscriptions.csv в data/snapshot/.

Сеть не нужна: PRIME_OFFLINE=1, внешние источники «недоступны» — заодно проверяется,
что отчёт строится и без них.
"""

import shutil
from pathlib import Path

import pytest

from prime import config
from prime.store import Store

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "snapshot"


@pytest.fixture
def env(tmp_path, monkeypatch):
    if not (SNAPSHOT / "payments.csv").exists():
        pytest.skip("нет снимка data/snapshot/payments.csv (возьмите из prime-l9-workshop/data)")
    cfg = (ROOT / "config.toml").read_text(encoding="utf-8").replace('source = "db"', 'source = "snapshot"')
    (tmp_path / "config.toml").write_text(cfg, encoding="utf-8")
    shutil.copytree(SNAPSHOT, tmp_path / "data" / "snapshot")
    monkeypatch.setenv("PRIME_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("PRIME_OFFLINE", "1")
    monkeypatch.setenv("TELEGRAM_TOKEN", "")
    monkeypatch.setenv("PRIME_DSN", "")
    settings = config.load_settings(root=tmp_path)
    store = Store(settings.db_path)
    yield settings, store
    store.close()
