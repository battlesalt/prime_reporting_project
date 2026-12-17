"""Дашборд мониторинга ПРАЙМ.

Запуск: uv run streamlit run dashboard/app.py

Показывает только то, что уже посчитано и сохранено в data/prime.sqlite командами
report / replay / backfill. К учебной базе не обращается: переключение фильтров
читает локальный файл, а не сервер, общий на всю группу.

Вёрстка в одну колонку с вкладками, чтобы дашборд читался и на телефоне.
"""

from contextlib import closing
from datetime import date, timedelta

import matplotlib.pyplot as plt
import streamlit as st

from prime import charts, factors
from prime import dashboard_data as dd
from prime.config import load_settings
from prime.sources import sberindex

st.set_page_config(page_title="ПРАЙМ · мониторинг", layout="centered")
settings = load_settings()
# Первый день данных в учебной базе — 06.01.2025, значит, первый возможный отчёт — на 07.01.2025.
FIRST_REPORT_DATE = date(2025, 1, 7)

RULE_TITLES = {
    "cancellations_spike": "Всплеск отмен подписок",
    "revenue_drop": "Падение выручки",
    "avg_payment_shift": "Сдвиг среднего платежа",
    "failed_payments_up": "Рост доли неуспешных платежей",
    "dau_drop": "Падение активности (DAU)",
    "data_quality": "Проблема с данными",
}
# Какую метрику отслеживает каждое правило — чтобы отметить дни тревог на её графике
RULE_METRIC = {
    "cancellations_spike": "cancellations_day",
    "revenue_drop": "revenue_day",
    "avg_payment_shift": "avg_payment_day",
    "failed_payments_up": "failed_share_day",
    "dau_drop": "dau_day",
}
TRENDS = [  # метрика, заголовок, формат
    ("revenue_day", "Выручка за день", "rub"),
    ("active_subs", "Активные подписки на конец дня", "count"),
    ("new_subs_day", "Новые подписки за день", "count"),
    ("cancellations_day", "Отмены за день", "count"),
    ("avg_payment_day", "Средний платёж", "rub_small"),
    ("failed_share_day", "Доля неуспешных платежей", "pct"),
    ("dau_day", "Активные клиенты за день (DAU)", "count"),
    ("stickiness", "DAU/MAU", "pct"),
]
STATUS_ICON = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
KPI_COMPARE_DAYS = 7


@st.cache_data(ttl=60)
def load_dates():
    with closing(dd.connect(settings.db_path)) as conn:
        return dd.report_dates(conn)


@st.cache_data(ttl=60)
def load_period(start, end):
    with closing(dd.connect(settings.db_path)) as conn:
        return {
            "metrics": dd.metrics(conn, start - timedelta(days=KPI_COMPARE_DAYS), end),
            "checks": dd.checks(conn, start, end),
            "alerts": dd.alerts(conn, start, end),
            "usd": dd.fx(conn, "USD", start - timedelta(days=1), end - timedelta(days=1)),
            "runs": dd.runs(conn),
        }


@st.cache_data(ttl=60)
def load_factors(report_date):
    with closing(dd.connect(settings.db_path)) as conn:
        return dd.factors(conn, report_date)


@st.cache_data(ttl=600)
def load_sberindex(dataset):
    with closing(dd.connect(settings.db_path)) as conn:
        return dd.sberindex(conn, dataset)


def show(fig) -> None:
    st.pyplot(fig)
    plt.close(fig)


st.title("ПРАЙМ · мониторинг")

try:
    dates = load_dates()
except FileNotFoundError:
    st.info("Данных пока нет. Запустите `uv run prime backfill --start 2026-03-01 --end 2026-08-31`.")
    st.stop()
if not dates:
    st.info("В хранилище нет ни одного отчёта. Запустите `uv run prime backfill ...` за нужный период.")
    st.stop()

# --- фильтры: период и дата отчёта ---
first, last = dates[0], dates[-1]
period = st.date_input("Период (даты отчётов)", value=(max(first, last - timedelta(days=55)), last),
                       min_value=first, max_value=last, format="DD.MM.YYYY")
if not isinstance(period, tuple) or len(period) != 2:
    st.info("Выберите начало и конец периода.")
    st.stop()
start, end = period
in_period = [d for d in dates if start <= d <= end]
if not in_period:
    st.info("За выбранный период отчётов нет.")
    st.stop()
selected = st.selectbox("Отчёт на дату", options=list(reversed(in_period)),
                        format_func=lambda d: f"{d:%d.%m.%Y} (данные за {d - timedelta(days=1):%d.%m})")

data = load_period(start, end)
# Дополнительная неделя нужна только для сравнения KPI, не для графиков.
kpi_long = data["metrics"]
long = kpi_long[kpi_long["report_date"] >= start]
checks_df, alerts_df = data["checks"], data["alerts"]

# --- главные числа на выбранную дату ---
tiles = [
    ("revenue_7d", "Выручка за 7 дней", charts.number_format("rub"), "normal"),
    ("active_subs", "Активные подписки", charts.number_format("count"), "normal"),
    ("churn_7d", "Отток за 7 дней", charts.number_format("pct"), "inverse"),
    ("stickiness", "DAU/MAU", charts.number_format("pct"), "normal"),
]
for row in (tiles[:2], tiles[2:]):
    for column, (name, label, fmt, color) in zip(st.columns(2), row):
        value, before, reliable = dd.kpi(kpi_long, selected, name, compare_days=KPI_COMPARE_DAYS)
        with column:
            if value is None:
                st.metric(label, "нет данных")
            else:
                delta = None if before in (None, 0) else f"{value / before - 1:+.1%} к неделе раньше".replace(".", ",")
                st.metric(label + ("" if reliable else " ⚠️"), fmt(value), delta, delta_color=color)

tab_summary, tab_metrics, tab_quality, tab_alerts, tab_factors, tab_external, tab_runs = st.tabs(
    ["Сводка", "Метрики", "Качество данных", "Аномалии", "Факторы", "Внешний фон", "Запуски"])

with tab_summary:
    if settings.dashboard_key:
        with st.expander("Посчитать отчёт за любую дату (как prime report --date ... --no-send)"):
            st.caption("Считает по учебной базе и сохраняет результат; в Telegram ничего не отправляет. "
                       "Расчёт занимает до пары минут.")
            last_possible = settings.last_data_day + timedelta(days=1)
            # В хранилище может оказаться дата за пределами учебных данных (например, от старых запусков) —
            # значение по умолчанию держим внутри допустимого диапазона, иначе Streamlit падает.
            run_date = st.date_input("Дата отчёта", value=min(max(last, FIRST_REPORT_DATE), last_possible),
                                     min_value=FIRST_REPORT_DATE, max_value=last_possible, format="DD.MM.YYYY",
                                     key="run_date")
            entered = st.text_input("Ключ доступа", type="password", key="run_key")
            if st.button("Посчитать"):
                if not dd.key_ok(entered, settings.dashboard_key):
                    st.error("Неверный ключ доступа.")
                else:
                    with st.spinner(f"Считаю отчёт на {run_date:%d.%m.%Y}…"):
                        ok, output = dd.run_report(settings.root, run_date)
                    if ok:
                        st.cache_data.clear()  # новая дата сразу появится в списке «Отчёт на дату»
                        st.success(f"Отчёт на {run_date:%d.%m.%Y} посчитан и сохранён.")
                        st.text(output)
                    else:
                        st.error(output)
    text = dd.report_text(settings.out_dir, selected)
    if text is None:
        st.info(f"Текст сводки на {selected:%d.%m.%Y} не сохранён в out/: метрики есть, а файл отчёта "
                "на этой машине не создавался. Пересчитать: `uv run prime report --date ... --no-send`.")
    else:
        st.caption("Та же сводка, что приходит в Telegram, вместе с текстом предупреждений.")
        st.text(text)

with tab_metrics:
    st.caption("Ось X — день, который описывает отчёт. 🟠 — сработало правило аномалий; "
               "⚪ разрыв линии — данные за день не прошли проверку качества и не считаются достоверными.")
    for name, title, kind in TRENDS:
        series = dd.metric_series(long, name)
        if series.empty or series["value"].isna().all():
            continue
        rules = [r for r, m in RULE_METRIC.items() if m == name]
        alert_days = set(alerts_df[alerts_df["rule"].isin(rules)]["day"])
        show(charts.metric_trend_figure(series, alert_days, title, kind))

with tab_quality:
    st.caption("🟩 в порядке · 🟨 предупреждение · 🟥 провал проверки. "
               "При провале метрики группы помечаются недостоверными, а бизнес-алёрты по ним не формируются.")
    show(charts.quality_figure(checks_df))
    problems = checks_df[checks_df["status"] != "ok"]
    if problems.empty:
        st.success("За период все проверки пройдены.")
    else:
        table = problems.assign(
            Статус=problems["status"].map(STATUS_ICON),
            Проверка=problems["name"].map(lambda n: charts.CHECK_TITLES.get(n, n)),
            День=problems["day"].map(lambda d: f"{d:%d.%m.%Y}"),
        )[["День", "Статус", "Проверка", "detail"]].rename(columns={"detail": "Что не так"})
        st.dataframe(table.iloc[::-1], hide_index=True)

with tab_alerts:
    kind = st.radio("Показать", ["Все", "Бизнес", "Данные"], horizontal=True)
    shown = alerts_df if kind == "Все" else alerts_df[alerts_df["kind"] == ("business" if kind == "Бизнес" else "data")]
    if shown.empty:
        st.info("За период предупреждений нет.")
    for alert in shown.itertuples():
        with st.expander(f"{alert.day:%d.%m.%Y} · {RULE_TITLES.get(alert.rule, alert.rule)}"):
            st.text(alert.message)

with tab_factors:
    fac = load_factors(selected)
    day = selected - timedelta(days=1)
    if not fac:
        st.info("Для этой даты факторный анализ не посчитан: недостаточно данных или невозможно рассчитать показатели за одну из двух недель.")
    else:
        st.caption("Выручка = активные подписки × платежей на подписку × средний платёж. "
                   "Последние 7 дней против предыдущих 7, цепные подстановки.")
        show(factors.waterfall_figure(fac, f"Выручка: 7 дней до {day:%d.%m} против предыдущих 7"))
        change = fac["revenue_curr"] - fac["revenue_prev"]
        st.write(f"Изменение выручки: **{change:+,.0f} ₽**".replace(",", " "))

with tab_external:
    usd = data["usd"]
    if not usd.empty:
        series = usd.rename(columns={"on_date": "day", "rate": "value"}).assign(reliable=True)
        show(charts.metric_trend_figure(series, set(), "Курс USD, ЦБ РФ", "rate"))
    cfg = settings.sberindex
    frame = load_sberindex(cfg["dataset"]) if cfg else None
    point = (sberindex.as_of(frame, selected - timedelta(days=1), cfg["publication_lag_days"], cfg["categories"])
             if frame is not None and not frame.empty else None)
    if point:
        show(charts.sberindex_figure(frame, point["month"], cfg["categories"]))
    elif usd.empty:
        st.info("Внешних данных за период нет.")

with tab_runs:
    with closing(dd.connect(settings.db_path)) as conn:
        st.write(f"Следующая дата отчёта для replay: **{dd.next_replay_date(conn, settings.replay_start):%d.%m.%Y}**")
    st.caption("Журнал запусков: report, replay по расписанию и backfill. Ошибки — в колонке detail.")
    st.dataframe(data["runs"], hide_index=True)

st.caption("Источник: data/prime.sqlite. Дашборд не обращается к учебной базе.")
