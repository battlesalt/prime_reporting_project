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
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)
    return path
