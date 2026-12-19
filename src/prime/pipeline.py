"""Отчёт за одну дату от начала до конца.

Порядок важен:
1. загрузка (только недостающие дни) → 2. проверки качества → 3. метрики →
4. алёрты → 5. факторы → 6. запись всех результатов одной транзакцией →
7. файл в out/ → 8. отправка в Telegram с отметкой каждого сообщения.

Если программа упадёт на шаге 8, повторный запуск пересчитает то же самое
(шаги 1–7 идемпотентны) и отправит только то, что ещё не ушло.
"""

import logging
from datetime import date, timedelta

from prime import anomalies, channels, charts, checks, extract, factors, metrics, report, telegram
from prime.config import Settings
from prime.context import Context
from prime.store import Store

log = logging.getLogger(__name__)


class NoDataForDate(ValueError):
    """Отчёт за дату, для которой в учебной базе уже нет данных."""

def explain_cancellations(store: Store, settings: Settings, day: date, found) -> None:
    """В день всплеска отмен (новый он или продолжается) — с каким каналом он связан.

    Разбивку по каналам запрашиваем только в такие дни: в обычный день она никому не нужна,
    а база общая. Результат дописывается в алёрт и в шапку сводки («За счёт чего»).
    """
    if not any(i["rule"] == "cancellations_spike" for i in found.incidents):
        return
    try:
        by_channel = channels.explain(extract.ensure_cancel_channels(store, settings, day))
    except Exception as error:
        # Разбивка — пояснение к алёрту, а не сам алёрт: из-за неё отчёт не должен падать
        log.warning("отмены по каналам за %s не получены (%s) — отчёт без разбивки", day, type(error).__name__)
        return
    if by_channel is None:
        log.info("отмены по каналам за %s недоступны (источник без таблицы clients)", day)
        return
    log.info("всплеск отмен за %s: основной прирост — канал %s", day, by_channel["top"])
    for incident in found.incidents:
        if incident["rule"] == "cancellations_spike":
            incident["why"] = by_channel["why"]
    for alert in found.alerts:
        if alert["rule"] == "cancellations_spike":
            alert["message"] += "\n" + "\n".join(by_channel["lines"])


def build(settings: Settings, store: Store, report_date: date) -> dict:
    """Шаги 1–6: посчитать и сохранить. Возвращает всё, что нужно для отправки."""
    day = report_date - timedelta(days=1)
    if day > settings.last_data_day:
        raise NoDataForDate(
            f"В учебной базе данные заканчиваются {settings.last_data_day:%d.%m.%Y}: отчёт на "
            f"{report_date:%d.%m.%Y} построить нельзя, последний возможный — на "
            f"{settings.last_data_day + timedelta(days=1):%d.%m.%Y}.")
    start = day - timedelta(days=settings.lookback_days)
    log.info("отчёт на %s: анализируем %s, история с %s", report_date, day, start)

    nonworking, cal_source = extract.ensure_calendar(store, settings, start, day)
    extract.ensure_raw(store, settings, start, day)
    mau = extract.ensure_mau(store, settings, day)
    fx = extract.ensure_fx(store, settings, [day, day - timedelta(days=7)])
    sber = extract.ensure_sberindex(store, settings, day)

    ctx = Context(settings=settings, report_date=report_date, day=day, raw=store.raw(start, day),
                  nonworking=nonworking, calendar_source=cal_source, fx=fx, mau=mau, sber=sber)
    check_rows = checks.run_checks(ctx)
    metric_rows = metrics.compute(ctx)
    found = anomalies.analyze(ctx)
    alerts = found.alerts
    explain_cancellations(store, settings, day, found)
    fac = factors.decompose(ctx)

    store.save_report(report_date, metric_rows, check_rows, alerts, fac)
    log.info("сохранено: метрик %d, проверок %d (не пройдено %d), предупреждений %d",
             len(metric_rows), len(check_rows), sum(c["status"] != "ok" for c in check_rows), len(alerts))

    m = metrics.as_dict(metric_rows)
    # шапка (вердикт, главные числа, «Что делать») + прежний отчёт деталями под спойлером
    text, html_text = report.format_summary(ctx, m, check_rows, fac, alerts, found.notes, found.incidents)
    out = settings.out_dir
    out.mkdir(parents=True, exist_ok=True)
    report_file = out / f"report_{report_date}.txt"
    report_file.write_text(text + "\n\n" + "\n\n".join(a["message"] for a in alerts), encoding="utf-8")
    chart = None
    if fac:
        chart = factors.waterfall(fac, f"Выручка: 7 дней до {day:%d.%m} против предыдущих 7",
                                  out / f"waterfall_{report_date}.png")
    sber_chart = None
    if sber.get("data"):
        cfg = settings.sberindex
        sber_chart = charts.sberindex_chart(store.sberindex(cfg["dataset"]), sber["data"]["month"],
                                            cfg["categories"], out / f"sberindex_{report_date}.png")
    sber_month = sber["data"]["month"] if sber.get("data") else None
    return {"text": text, "html": html_text, "alerts": alerts, "chart": chart, "sber_chart": sber_chart,
            "sber_month": sber_month, "report_file": report_file}


def deliver(settings: Settings, store: Store, report_date: date, built: dict) -> int:
    """Шаг 8. Каждое сообщение отмечается после успешной отправки — повтор его не продублирует."""
    if not settings.telegram_token or not settings.chat_id:
        log.warning("Telegram не настроен (TELEGRAM_TOKEN в .env, chat_id в config.toml) — отчёт только в out/")
        return 0
    token, chat = settings.telegram_token, settings.chat_id
    # Картинки (каскад факторов, СберИндекс) в чат не отправляем: они на вкладках «Факторы» и
    # «Внешний фон» дашборда, а в чате остаётся короткая сводка. Файлы по-прежнему лежат в out/.
    queue = [("report", lambda: telegram.send_message(token, chat, built["html"], parse_mode="HTML"))]
    for alert in built["alerts"]:
        queue.append((f"alert:{alert['rule']}",
                      lambda text=alert["message"]: telegram.send_message(token, chat, text)))

    sent = 0
    for kind, send in queue:
        # график СберИндекса раз в месяц: проверяем отправку за любую дату, остальное — за эту
        already = store.was_sent_ever(kind) if kind.startswith("chart_sberindex:") else store.was_sent(report_date, kind)
        if already:
            log.info("telegram: %s за %s уже отправлен, пропускаем", kind, report_date)
            continue
        send()
        store.mark_sent(report_date, kind)
        sent += 1
    return sent


def preview(built: dict) -> str:
    """То, что ушло бы в Telegram: сообщения по порядку, картинки — именами файлов."""
    parts = [("сводка", built["text"])]
    for alert in built["alerts"]:
        parts.append((f"алёрт: {alert['rule']}", alert["message"]))
    return "\n\n".join(f"────── сообщение {i}: {title} ──────\n{body}"
                       for i, (title, body) in enumerate(parts, 1))
