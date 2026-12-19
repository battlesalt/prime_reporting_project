"""Дашборд мониторинга ПРАЙМ.

Запуск: uv run streamlit run dashboard/app.py

Показывает только то, что уже посчитано и сохранено в data/prime.sqlite командами
report / replay / backfill. К учебной базе не обращается: переключение фильтров
читает локальный файл, а не сервер, общий на всю группу.

Вёрстка в одну колонку с вкладками, чтобы дашборд читался и на телефоне.
"""

from contextlib import closing
from html import escape
from datetime import date, timedelta

import matplotlib.pyplot as plt
import streamlit as st

from prime import charts, factors
from prime import dashboard_data as dd
from prime.config import load_settings
from prime.sources import sberindex

st.set_page_config(page_title="ПРАЙМ · мониторинг", page_icon="📊", layout="centered")
# Немного CSS поверх темы Streamlit: компактная шапка для телефона, плашка вердикта, плитки 2×2.
st.markdown("""
<style>
.block-container {padding-top: 1.6rem; padding-bottom: 3rem;}
h1.prime-title {font-size: 1.45rem; font-weight: 700; margin: 0; padding: 0;}
.prime-sub {color: #6b7280; font-size: .85rem; margin: 2px 0 12px;}
.banner {border-radius: 14px; padding: 14px 16px; margin: 6px 0 14px; border: 1px solid;}
.banner.ok   {background: #ecf7f0; border-color: #c4e6d0;}
.banner.warn {background: #fff7e0; border-color: #f3dc94;}
.banner.bad  {background: #fdeeee; border-color: #f2c0c0;}
.banner .t {font-weight: 700; font-size: 1.05rem; margin-bottom: 4px;}
.banner .r {font-size: .92rem; line-height: 1.45; margin-top: 5px;}
.banner .r b {font-weight: 600;}
.kpis {display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 4px 0 18px;}
.kpi {background: #f5f6f8; border-radius: 14px; padding: 11px 13px;}
.kpi .l {font-size: .78rem; color: #6b7280;}
.kpi .v {font-size: 1.4rem; font-weight: 650; margin: 2px 0 4px; white-space: nowrap;}
.kpi .d {font-size: .74rem; border-radius: 999px; padding: 1px 8px; display: inline-block;}
.kpi .d.good {background: #e3f4e9; color: #1f7a45;}
.kpi .d.bad  {background: #fbe4e4; color: #b42318;}
.kpi .d.flat {background: #eceef1; color: #4b5563;}
.kpi .d {font-weight: 600;}
.kpi .c {display: block; font-size: .72rem; color: #6b7280; margin-top: 3px; white-space: nowrap;}
</style>
""", unsafe_allow_html=True)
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


st.markdown('<h1 class="prime-title">📊 ПРАЙМ · мониторинг</h1>'
            '<div class="prime-sub">Ежедневный отчёт о подписке: выручка, подписки, качество данных</div>',
            unsafe_allow_html=True)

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
col_date, col_period = st.columns(2)
with col_period:
    period = st.date_input("Период графиков", value=(max(first, last - timedelta(days=55)), last),
                           min_value=first, max_value=last, format="DD.MM.YYYY")
if not isinstance(period, tuple) or len(period) != 2:
    st.info("Выберите начало и конец периода.")
    st.stop()
start, end = period
in_period = [d for d in dates if start <= d <= end]
if not in_period:
    st.info("За выбранный период отчётов нет.")
    st.stop()
with col_date:
    selected = st.selectbox("Отчёт на дату", options=list(reversed(in_period)),
                            format_func=lambda d: f"{d:%d.%m.%Y} (данные за {d - timedelta(days=1):%d.%m})")

data = load_period(start, end)
# Дополнительная неделя нужна только для сравнения KPI, не для графиков.
kpi_long = data["metrics"]
long = kpi_long[kpi_long["report_date"] >= start]
checks_df, alerts_df = data["checks"], data["alerts"]

# --- вердикт на выбранную дату: та же шапка, что ушла в Telegram ---
summary = dd.split_summary(dd.report_text(settings.out_dir, selected))
if summary:
    level, title = summary["level"], summary["title"]
    banner_rows = [(label, text) for label, text in summary["lines"]
                   if label in ("Что случилось", "За счёт чего", "Продолжается", "Данные", "Внешние данные",
                                "Что делать")]
else:  # отчёт посчитан до появления шапки или файла out/ на этой машине нет
    level, title = dd.fallback_verdict(checks_df, alerts_df, selected)
    banner_rows = []
icon = {"ok": "🟢", "warn": "🟡", "bad": "🔴"}[level]
rows_html = "".join(f'<div class="r"><b>{escape(label)}:</b> {escape(text)}</div>' if label
                    else f'<div class="r">{escape(text)}</div>' for label, text in banner_rows)
st.markdown(f'<div class="banner {level}"><div class="t">{icon} {selected:%d.%m.%Y} — {escape(title)}</div>'
            f'{rows_html}</div>', unsafe_allow_html=True)

# --- главные числа: плитки 2×2 (и на телефоне тоже) ---
tiles = [
    ("revenue_7d", "Выручка за 7 дней", charts.number_format("rub"), "normal"),
    ("active_subs", "Активные подписки", charts.number_format("count"), "normal"),
    ("churn_7d", "Отток за 7 дней", charts.number_format("pct"), "inverse"),
    ("stickiness", "DAU/MAU", charts.number_format("pct"), "normal"),
]
cards = []
for name, label, fmt, direction in tiles:
    value, before, reliable = dd.kpi(kpi_long, selected, name, compare_days=KPI_COMPARE_DAYS)
    if value is None or (value == 0 and not reliable):
        cards.append(f'<div class="kpi"><div class="l">{label}</div><div class="v">—</div>'
                     f'<span class="d flat">нет данных</span></div>')
        continue
    if not reliable:
        badge = '<span class="d flat">⚠️ неполные данные</span>'
    elif before in (None, 0):
        badge = '<span class="c">не с чем сравнить</span>'
    else:
        # Знак — направление изменения; цвет — хорошо это или плохо. Для оттока рост — плохо,
        # поэтому «+» у оттока красный: цвет отвечает на вопрос руководителя, а не повторяет знак.
        change = value / before - 1
        good = (change > 0) == (direction == "normal")
        kind = "flat" if abs(change) < 0.005 else ("good" if good else "bad")
        sign = "+" if change > 0 else "−" if change < 0 else "±"
        badge = (f'<span class="d {kind}">{sign}{abs(change):.1%}</span>'.replace(".", ",")
                 + '<span class="c">к прошлой неделе</span>')
    cards.append(f'<div class="kpi"><div class="l">{label}</div><div class="v">{escape(fmt(value))}</div>{badge}</div>')
st.markdown(f'<div class="kpis">{"".join(cards)}</div>', unsafe_allow_html=True)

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
    if summary:
        text = summary["details"]  # шапка уже наверху, здесь — полный отчёт
    if text is None:
        st.info(f"Текст сводки на {selected:%d.%m.%Y} не сохранён в out/: метрики есть, а файл отчёта "
                "на этой машине не создавался. Пересчитать: `uv run prime report --date ... --no-send`.")
    else:
        st.caption("Полный отчёт и тексты предупреждений — то, что в Telegram свёрнуто под «Детали».")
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
