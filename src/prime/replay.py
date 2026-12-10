"""Учебное время: каждый запуск обрабатывает следующий день истории (как в практикуме Л9).

Отметка о дне ставится последней — после записи результатов и отправки сообщений.
Поэтому:
- сбой посреди дня → следующий запуск берёт тот же день; результаты перезаписываются
  одной транзакцией, уже отправленные сообщения не дублируются;
- компьютер был выключен → следующий запуск берёт первый необработанный день, а не «сегодня».
"""

import logging
from datetime import date, timedelta

from prime import pipeline
from prime.config import Settings
from prime.store import Store

log = logging.getLogger(__name__)

STATE_KEY = "replay_last_done"


def next_report_date(settings: Settings, store: Store) -> date:
    done = store.get_state(STATE_KEY)
    return settings.replay_start if done is None else date.fromisoformat(done) + timedelta(days=1)


def run_next_day(settings: Settings, store: Store, send: bool = True, fail: bool = False,
                 on_built=None) -> date | None:
    report_date = next_report_date(settings, store)
    if report_date - timedelta(days=1) > settings.last_data_day:
        log.warning("replay: история закончилась %s — обрабатывать нечего. Выключите расписание",
                    settings.last_data_day)
        return None
    log.info("replay: дата отчёта %s", report_date)

    built = pipeline.build(settings, store, report_date)
    if on_built:
        on_built(built)
    if fail:
        # Учебный сбой в худшем месте: результаты записаны, сообщения не отправлены, отметки нет
        raise RuntimeError("учебный сбой: результаты записаны, сообщения и отметка о дне — нет")
    if send:
        pipeline.deliver(settings, store, report_date, built)
    store.set_state(STATE_KEY, report_date.isoformat())
    log.info("replay: %s обработан", report_date)
    return report_date
