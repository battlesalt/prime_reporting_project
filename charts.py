"""График внешнего фона для Telegram: индекс реальных расходов СберИндекса.

Одна ось: обе линии — индексы с общей базой (декабрь 2018 = 100), поэтому сравнимы напрямую.
На графике только месяцы, опубликованные к дате отчёта (то же правило, что и в тексте сводки).
Подписи стоят на концах линий: так график читается без легенды и без цвета.
"""

from datetime import date
from pathlib import Path

import pandas as pd

# Категориальные цвета проверены на различимость (в том числе при нарушениях цветового зрения)
COLORS = ["#257de0", "#f47230"]
TEXT, TEXT_SECONDARY, GRID = "#191919", "#666666", "#e6e6e6"
MONTHS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
MONTHS_FULL = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь",
               "октябрь", "ноябрь", "декабрь"]


def sberindex_chart(frame: pd.DataFrame, last_month: date, categories: list[str],
                    path: Path, months: int = 24) -> Path:
    """График СберИндекса в PNG — для Telegram."""
    import matplotlib.pyplot as plt

    fig = sberindex_figure(frame, last_month, categories, months)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)
    return path


def sberindex_figure(frame: pd.DataFrame, last_month: date, categories: list[str], months: int = 24):
    """График СберИндекса как фигура matplotlib — для файла и для дашборда."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    first = (pd.Timestamp(last_month) - pd.DateOffset(months=months - 1)).date()
    data = frame[(frame["month"] >= first) & (frame["month"] <= last_month)]

    fig, ax = plt.subplots(figsize=(7, 4), dpi=150)
    ends = []
    for color, category in zip(COLORS, categories):
        series = data[data["category"] == category].sort_values("month")
        if series.empty:
            continue
        x = pd.to_datetime(series["month"])
        ax.plot(x, series["value"], color=color, linewidth=2, solid_capstyle="round")
        ax.scatter(x.iloc[-1:], series["value"].iloc[-1:], color=color, s=36, zorder=3,
                   edgecolors="white", linewidths=1.5)
        ends.append([x.iloc[-1], float(series["value"].iloc[-1]), category])

    # Подписи на концах линий; если значения близко, разводим их по вертикали
    ends.sort(key=lambda e: e[1])
    span = ax.get_ylim()[1] - ax.get_ylim()[0]
    for i in range(1, len(ends)):
        if ends[i][1] - ends[i - 1][1] < 0.06 * span:
            ends[i][1] = ends[i - 1][1] + 0.06 * span
    for x_end, y_label, category in ends:
        value = float(data[(data["category"] == category) & (data["month"] == last_month)]["value"].iloc[0])
        ax.annotate(f"{category} {value:.1f}".replace(".", ","), (x_end, y_label),
                    xytext=(8, 0), textcoords="offset points", va="center", fontsize=9, color=TEXT)

    ticks = pd.date_range(pd.Timestamp(first), pd.Timestamp(last_month), freq="3MS")
    ax.set_xticks(ticks, [f"{MONTHS[t.month - 1]}\n{t.year}" if t.month == 1 or t == ticks[0]
                          else MONTHS[t.month - 1] for t in ticks], fontsize=8, color=TEXT_SECONDARY)
    ax.tick_params(axis="y", labelsize=8, colors=TEXT_SECONDARY, length=0)
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.margins(x=0.02)

    fig.text(0.06, 0.95, "Реальные расходы населения, СберИндекс", fontsize=11, color=TEXT, va="top")
    fig.text(0.06, 0.89, "индекс с сезонной корректировкой, декабрь 2018 = 100 · последний опубликованный месяц: "
                         f"{MONTHS_FULL[last_month.month - 1]} {last_month.year}", fontsize=8, color=TEXT_SECONDARY,
             va="top")
    fig.subplots_adjust(left=0.06, right=0.8, top=0.82, bottom=0.12)
    return fig


# --- графики дашборда ---

SERIES = "#257de0"
ALERT = "#f18a59"        # статусный «serious»: день, когда сработало правило
UNRELIABLE = "#9c9c9c"
STATUS = {"ok": "#0aac23", "warn": "#fbb315", "fail": "#dc3c3d", "skip": "#efefef"}

CHECK_TITLES = {
    "payments_present": "Платежи есть",
    "payments_volume": "Объём платежей",
    "payments_complete_day": "День выгружен целиком",
    "avg_payment_range": "Средний платёж в норме",
    "subscriptions_present": "Новые подписки есть",
    "sessions_volume": "Объём сессий",
    "two_weeks_complete": "Две недели без пропусков",
    "external_fx": "Курс ЦБ",
    "external_calendar": "Календарь",
    "external_sberindex": "СберИндекс",
}


def number_format(kind: str):
    """Форматер чисел для подписей: rub, rub_small, count, pct, rate."""
    def rub(v, _=None):
        return f"{v / 1e6:.1f} млн ₽".replace(".", ",") if abs(v) >= 1e6 else f"{v / 1e3:.0f} тыс. ₽"

    def count(v, _=None):
        return f"{v:,.0f}".replace(",", " ")

    def pct(v, _=None):
        return f"{v:.1%}".replace(".", ",")

    def rub_small(v, _=None):
        return f"{v:,.0f} ₽".replace(",", " ")

    def rate(v, _=None):
        return f"{v:.2f} ₽".replace(".", ",")

    return {"rub": rub, "rub_small": rub_small, "count": count, "pct": pct, "rate": rate}[kind]


def metric_trend_figure(series: pd.DataFrame, alert_days: set, title: str, kind: str):
    """Динамика одной метрики по дням.

    Сплошная линия — достоверные дни. Недостоверные (не прошли проверку качества) — разрыв
    линии и пустая серая точка: пропуск данных не выглядит как падение. Оранжевая точка —
    в этот день сработало правило аномалий.
    """
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    fmt = number_format(kind)
    x = pd.to_datetime(series["day"])
    y = series["value"].astype(float)
    ok = series["reliable"].astype(bool)

    fig, ax = plt.subplots(figsize=(7, 2.6), dpi=150)
    ax.plot(x, y.where(ok), color=SERIES, linewidth=2, solid_capstyle="round")
    if (~ok).any():
        ax.scatter(x[~ok], y[~ok], s=28, facecolors="white", edgecolors=UNRELIABLE, linewidths=1.5, zorder=3)
    hit = series["day"].isin(alert_days)
    if hit.any():
        ax.scatter(x[hit], y[hit], s=56, color=ALERT, edgecolors="white", linewidths=1.5, zorder=4)
    if len(series) and pd.notna(y.iloc[-1]):
        ax.annotate(fmt(y.iloc[-1]), (x.iloc[-1], y.iloc[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=8, color=TEXT)

    ax.set_title(title, loc="left", fontsize=10, color=TEXT)
    ax.yaxis.set_major_formatter(FuncFormatter(fmt))
    ax.tick_params(labelsize=8, colors=TEXT_SECONDARY, length=0)
    ax.xaxis.set_major_formatter(matplotlib.dates.DateFormatter("%d.%m"))
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    fig.subplots_adjust(left=0.13, right=0.86, top=0.86, bottom=0.14)
    return fig


def quality_figure(checks: pd.DataFrame):
    """Сетка «проверка × день»: зелёный — в порядке, жёлтый — предупреждение, красный — провал."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    days = sorted(checks["day"].unique())
    names = [n for n in CHECK_TITLES if n in set(checks["name"])]
    status = {(r.name, r.day): r.status for r in checks.itertuples()}

    height = 0.8 + 0.28 * len(names)
    fig, ax = plt.subplots(figsize=(7, height), dpi=150)
    for row, name in enumerate(names):
        for col, day in enumerate(days):
            color = STATUS.get(status.get((name, day), "skip"), STATUS["skip"])
            ax.add_patch(Rectangle((col + 0.06, row + 0.08), 0.88, 0.84, color=color, linewidth=0))
    ax.set_xlim(0, len(days))
    ax.set_ylim(len(names), 0)
    ax.set_yticks([i + 0.5 for i in range(len(names))], [CHECK_TITLES[n] for n in names], fontsize=8, color=TEXT)
    step = max(1, len(days) // 8)
    ax.set_xticks([i + 0.5 for i in range(0, len(days), step)],
                  [days[i].strftime("%d.%m") for i in range(0, len(days), step)], fontsize=8, color=TEXT_SECONDARY)
    ax.tick_params(length=0)
    for side in ax.spines.values():
        side.set_visible(False)
    fig.subplots_adjust(left=0.3, right=0.98, top=0.97, bottom=0.12 / height * 3)
    return fig
