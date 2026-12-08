import dataclasses
import logging
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from prime import pipeline, replay, telegram
from prime.log import setup_logging


def count(store, table):
    return store.conn.execute(f"select count(*) from {table}").fetchone()[0]


def test_factors_add_up(env):
    settings, store = env
    built = pipeline.build(settings, store, date(2026, 8, 24))
    f = dict(store.conn.execute("select step, value from factors where report_date = '2026-08-24'").fetchall())
    assert f["revenue_prev"] + f["active"] + f["frequency"] + f["price"] == pytest.approx(f["revenue_curr"])
    assert built["chart"].exists()


def test_rerun_does_not_duplicate(env):
    settings, store = env
    pipeline.build(settings, store, date(2026, 8, 24))
    before = {t: count(store, t) for t in ("raw_daily", "metrics", "checks", "alerts", "factors")}
    pipeline.build(settings, store, date(2026, 8, 24))
    assert {t: count(store, t) for t in before} == before


def test_missing_day_is_data_problem_not_revenue_drop(env):
    settings, store = env
    # 14 и 15 апреля 2026 в снимке нет ни одного платежа
    first = pipeline.build(settings, store, date(2026, 4, 15))
    second = pipeline.build(settings, store, date(2026, 4, 16))
    assert "data_quality" in {a["rule"] for a in first["alerts"]}
    assert not second["alerts"]  # та же проблема второй день: без повторного сообщения
    for report_date in ("2026-04-15", "2026-04-16"):
        reliable = store.conn.execute(
            "select reliable from metrics where report_date = ? and name = 'revenue_day'", (report_date,)).fetchone()[0]
        assert reliable == 0  # выручка помечена недостоверной, а не «упала до нуля»
    assert not store.conn.execute("select 1 from alerts where rule = 'revenue_drop'").fetchall()


def test_one_event_one_alert(env):
    settings, store = env
    first = pipeline.build(settings, store, date(2026, 8, 23))   # 22.08 — массовые отмены
    second = pipeline.build(settings, store, date(2026, 8, 24))  # 23.08 — продолжаются
    assert "cancellations_spike" in {a["rule"] for a in first["alerts"]}
    assert "cancellations_spike" not in {a["rule"] for a in second["alerts"]}


def test_replay_after_crash_continues_same_day(env):
    settings, store = env
    settings = dataclasses.replace(settings, replay_start=date(2026, 8, 20))
    assert replay.run_next_day(settings, store, send=False) == date(2026, 8, 20)
    with pytest.raises(RuntimeError):
        replay.run_next_day(settings, store, send=False, fail=True)  # сбой на 21.08
    assert replay.next_report_date(settings, store) == date(2026, 8, 21)  # день не потерян
    assert replay.run_next_day(settings, store, send=False) == date(2026, 8, 21)
    assert count(store, "metrics") == 2 * 19  # по набору метрик на каждую дату, без дублей


def test_replay_stops_after_history(env):
    settings, store = env
    settings = dataclasses.replace(settings, replay_start=date(2026, 9, 5))
    assert replay.run_next_day(settings, store, send=False) is None


def test_deliver_once_and_token_not_logged(env, monkeypatch, tmp_path):
    settings, store = env
    token = "123456:SECRET-token-for-test"
    settings = dataclasses.replace(settings, telegram_token=token, chat_id="42")
    monkeypatch.delenv("PRIME_OFFLINE")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    received = []

    class FakeTelegram(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), FakeTelegram)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(telegram, "API", f"http://127.0.0.1:{server.server_port}/bot{{token}}/{{method}}")

    log_file = tmp_path / "logs" / "prime.log"
    setup_logging(log_file, secrets=[token], level=logging.DEBUG)
    logging.getLogger("prime").info("адрес для проверки: /bot%s/sendMessage", token)

    built = pipeline.build(settings, store, date(2026, 8, 23))
    first = pipeline.deliver(settings, store, date(2026, 8, 23), built)
    second = pipeline.deliver(settings, store, date(2026, 8, 23), built)
    server.shutdown()

    assert first == len(received) >= 3     # отчёт, каскад, предупреждения
    assert second == 0                     # повторный запуск ничего не дублирует
    assert token not in log_file.read_text(encoding="utf-8")


def test_telegram_error_does_not_leak_token(env, monkeypatch, tmp_path):
    """403 от Telegram: в журнале и в тексте ошибки нет токена, но есть причина."""
    settings, store = env
    token = "9999999999:LEAK-check-token"
    settings = dataclasses.replace(settings, telegram_token=token, chat_id="9999999999")
    monkeypatch.delenv("PRIME_OFFLINE")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")

    class Forbidden(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = b'{"ok": false, "error_code": 403, "description": "Forbidden: bots can\'t send messages to bots"}'
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Forbidden)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(telegram, "API", f"http://127.0.0.1:{server.server_port}/bot{{token}}/{{method}}")
    log_file = tmp_path / "logs" / "prime.log"
    setup_logging(log_file, secrets=[token])

    built = pipeline.build(settings, store, date(2026, 8, 23))
    with pytest.raises(telegram.TelegramError) as caught:
        try:
            pipeline.deliver(settings, store, date(2026, 8, 23), built)
        except telegram.TelegramError:
            logging.getLogger("prime").exception("запуск упал")  # как в cli.py
            raise
    server.shutdown()

    assert "bots can't send messages to bots" in str(caught.value)
    assert token not in str(caught.value)
    assert token not in log_file.read_text(encoding="utf-8")
    assert not store.was_sent(date(2026, 8, 23), "report")  # не отправилось — не отмечено
