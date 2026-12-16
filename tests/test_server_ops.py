"""Что нужно серверу: сообщение о сбое запуска без секретов и своя стартовая дата replay.

Тесты не требуют ни снимка Л9, ни учебной базы, ни настоящего Telegram: отправка подменена.
"""

from datetime import date
from pathlib import Path

import pytest

from prime import cli, config, telegram
from prime.store import Store

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "123456:SECRET-TOKEN-VALUE"


@pytest.fixture
def make_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("PRIME_CONFIG", str(ROOT / "config.toml"))
    monkeypatch.delenv("PRIME_OFFLINE", raising=False)
    monkeypatch.delenv("PRIME_REPLAY_START", raising=False)

    def make(token: str | None = TOKEN):
        if token is None:
            monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
        else:
            monkeypatch.setenv("TELEGRAM_TOKEN", token)
        return config.load_settings(root=tmp_path), Store(tmp_path / "state.sqlite")

    return make


def test_replay_start_can_be_set_on_the_server(make_settings, monkeypatch):
    settings, _ = make_settings()
    assert settings.replay_start == date(2026, 3, 1)             # как в config.toml
    monkeypatch.setenv("PRIME_REPLAY_START", "2026-08-15")
    settings, _ = make_settings()
    assert settings.replay_start == date(2026, 8, 15)


def test_failure_message_has_command_date_and_type_but_no_secrets(make_settings, monkeypatch):
    settings, store = make_settings()
    sent = []
    monkeypatch.setattr(telegram, "send_message", lambda token, chat, text: sent.append((token, chat, text)))
    error = RuntimeError("connect postgresql://login:SUPER-PASSWORD@62.83.95.62:5432/prime failed")

    cli.notify_failure(settings, store, "replay", error)

    assert len(sent) == 1
    token, chat, text = sent[0]
    assert token == TOKEN and chat == settings.chat_id
    assert "replay" in text and "01.03.2026" in text and "RuntimeError" in text
    assert "SUPER-PASSWORD" not in text and "62.83.95.62" not in text and TOKEN not in text


def test_failure_message_names_the_day_that_will_be_retried(make_settings, monkeypatch):
    settings, store = make_settings()
    store.set_state("replay_last_done", "2026-08-22")
    sent = []
    monkeypatch.setattr(telegram, "send_message", lambda token, chat, text: sent.append(text))
    cli.notify_failure(settings, store, "replay", RuntimeError("x"))
    assert "23.08.2026" in sent[0]


def test_no_token_no_message(make_settings, monkeypatch):
    settings, store = make_settings(token=None)
    sent = []
    monkeypatch.setattr(telegram, "send_message", lambda *args: sent.append(args))
    cli.notify_failure(settings, store, "replay", RuntimeError("x"))
    assert not sent


def test_telegram_failure_does_not_hide_the_original_error(make_settings, monkeypatch):
    settings, store = make_settings()

    def down(token, chat, text):
        raise telegram.TelegramError("сеть недоступна")

    monkeypatch.setattr(telegram, "send_message", down)
    cli.notify_failure(settings, store, "replay", RuntimeError("x"))   # не должно бросить исключение
