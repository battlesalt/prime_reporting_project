"""Командная строка: uv run prime <команда>.

  prime report --date 2026-08-24 [--no-send]   отчёт за дату
  prime replay [--no-send] [--fail]            следующий день учебного времени
  prime backfill --start ... --end ...         пересчёт периода без отправки в Telegram
  prime status                                 журнал запусков и состояние replay
  prime check                                  настройки, база и внешние API отвечают?
"""

import argparse
import logging
import os
import sys
from datetime import date, timedelta

from filelock import FileLock, Timeout

from prime import config, pipeline, replay, telegram
from prime.log import mask, password_from_dsn, setup_logging
from prime.store import Store

log = logging.getLogger("prime")


def notify_failure(settings: config.Settings, store: Store, command: str, error: Exception) -> None:
    """Запуск по расписанию упал: сообщаем в Telegram. В тексте только команда, дата и тип ошибки."""
    if not settings.telegram_token or not settings.chat_id or settings.offline:
        return
    try:
        day = replay.next_report_date(settings, store)
        text = (f"⛔ prime {command} за {day:%d.%m.%Y}: запуск упал ({type(error).__name__}). "
                "Подробности в logs/prime.log. Следующий запуск повторит этот день.")
        telegram.send_message(settings.telegram_token, settings.chat_id, text)
    except Exception as notify_error:
        log.warning("не удалось отправить сообщение о сбое: %s", type(notify_error).__name__)


def cmd_report(settings, store, args) -> date:
    built = pipeline.build(settings, store, args.date)
    if args.no_send:
        print(pipeline.preview(built))
    else:
        pipeline.deliver(settings, store, args.date, built)
    print(f"\nОтчёт сохранён: {built['report_file'].relative_to(settings.root)}")
    return args.date


def cmd_replay(settings, store, args) -> date | None:
    echo = (lambda built: print(pipeline.preview(built))) if args.no_send else None
    done = replay.run_next_day(settings, store, send=not args.no_send, fail=args.fail, on_built=echo)
    if done:
        print(f"Обработана дата отчёта {done:%d.%m.%Y}")
    return done


def cmd_backfill(settings, store, args) -> None:
    day, n_alerts = args.start, 0
    while day <= args.end:
        built = pipeline.build(settings, store, day)
        n_alerts += sum(a["kind"] != "info" for a in built["alerts"])
        day += timedelta(days=1)
    print(f"Пересчитано дат: {(args.end - args.start).days + 1}, предупреждений: {n_alerts}. В Telegram ничего не отправлялось")


def cmd_status(settings, store, args) -> None:
    print("replay: следующая дата отчёта", replay.next_report_date(settings, store))
    rows = store.conn.execute(
        "select started_at, command, report_date, status, coalesce(detail, '') from runs order by id desc limit ?",
        (args.limit,),
    ).fetchall()
    print(f"\nПоследние {len(rows)} запусков:")
    for r in rows:
        print("  " + " | ".join(str(x) for x in r))


def cmd_check(settings, store, args) -> None:
    import requests

    print("Настройки:", settings)
    if settings.source == "db":
        try:
            engine = config.get_engine(settings)
            from sqlalchemy import text

            with engine.connect() as conn:
                n = conn.execute(text(f"select count(*) from {settings.schema}.tariffs")).scalar()
            engine.dispose()
            print(f"Учебная база: отвечает, тарифов {n}")
        except Exception as error:
            print(f"Учебная база: ошибка {type(error).__name__}")
    for name, url in {"ЦБ РФ": "https://www.cbr.ru/scripts/XML_daily.asp",
                      "Календарь": "https://isdayoff.ru/api/getdata?year=2026"}.items():
        try:
            print(f"{name}: код {requests.get(url, timeout=5).status_code}")
        except requests.RequestException as error:
            print(f"{name}: не отвечает ({type(error).__name__})")
    print("Telegram:", "настроен" if settings.telegram_token and settings.chat_id else "не настроен")


def main() -> None:
    parser = argparse.ArgumentParser(prog="prime", description="Мониторинг подписки ПРАЙМ")
    commands = parser.add_subparsers(dest="command", required=True)

    p = commands.add_parser("report", help="отчёт за одну дату")
    p.add_argument("--date", type=date.fromisoformat, required=True, help="дата отчёта, ГГГГ-ММ-ДД")
    p.add_argument("--no-send", action="store_true", help="не отправлять в Telegram, напечатать в консоль")

    p = commands.add_parser("replay", help="обработать следующий день учебного времени")
    p.add_argument("--no-send", action="store_true", help="не отправлять в Telegram")
    p.add_argument("--fail", action="store_true", help="учебный сбой посреди обработки дня")

    p = commands.add_parser("backfill", help="пересчитать период без отправки в Telegram")
    p.add_argument("--start", type=date.fromisoformat, required=True)
    p.add_argument("--end", type=date.fromisoformat, required=True)

    p = commands.add_parser("status", help="журнал запусков")
    p.add_argument("--limit", type=int, default=15)

    commands.add_parser("check", help="проверить настройки, базу и внешние API")

    args = parser.parse_args()
    settings = config.load_settings()
    secrets = [settings.telegram_token, password_from_dsn(settings.dsn)]
    setup_logging(settings.log_file, secrets=secrets)
    log.info("запуск: prime %s", " ".join(sys.argv[1:]))
    log.info("настройки: %s", settings)

    # Один считающий запуск за раз: replay из cron, report из терминала или из дашборда.
    # Два запуска одновременно писали бы в одну SQLite и могли бы отправить одно и то же дважды.
    lock = None
    if args.command in ("report", "replay", "backfill"):
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(settings.db_path.with_suffix(".lock"))
        try:
            lock.acquire(timeout=float(os.getenv("PRIME_LOCK_WAIT", "60")))
        except Timeout:
            log.error("prime %s: другой запуск ещё идёт, этот не выполнен", args.command)
            print("Другой запуск (replay, report или backfill) ещё идёт. Повторите через минуту.")
            sys.exit(3)

    store = Store(settings.db_path)
    handlers = {"report": cmd_report, "replay": cmd_replay, "backfill": cmd_backfill,
                "status": cmd_status, "check": cmd_check}
    run_id = None if args.command in ("status", "check") else store.run_started(
        args.command, getattr(args, "date", None))
    try:
        result = handlers[args.command](settings, store, args)
        if run_id:
            store.run_finished(run_id, "ok", report_date=result if isinstance(result, date) else None)
    except pipeline.NoDataForDate as error:
        log.error("%s", error)
        print(error)
        if run_id:
            store.run_finished(run_id, "error", str(error)[:500])
        sys.exit(2)
    except Exception as error:
        # Без этого ошибка уйдёт в терминал, которого у запуска по расписанию нет
        log.exception("запуск упал")
        print(f"Запуск упал: {type(error).__name__}. Подробности в logs/prime.log")
        if run_id:
            store.run_finished(run_id, "error", mask(f"{type(error).__name__}: {error}", secrets)[:500])
        if args.command == "replay" and not args.no_send:
            notify_failure(settings, store, args.command, error)
        sys.exit(1)
    finally:
        store.close()
        if lock is not None:
            lock.release()
    log.info("готово")


if __name__ == "__main__":
    main()
