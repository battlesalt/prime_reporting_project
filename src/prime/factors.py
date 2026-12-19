"""Факторный анализ выручки: последние 7 дней против предыдущих 7.

Модель: Выручка = Активные подписки × Платежей на подписку × Средний платёж
  A — среднее число активных подписок на конец дня за неделю;
  F = успешные платежи за неделю / A;
  P = выручка за неделю / успешные платежи.
A × F × P = выручка ровно, поэтому разложение сходится без остатка.

Цепные подстановки (как на семинаре С6), порядок A → F → P:
  вклад A = (A₁ − A₀) · F₀ · P₀
  вклад F = A₁ · (F₁ − F₀) · P₀
  вклад P = A₁ · F₁ · (P₁ − P₀)
Порядок подстановки влияет на распределение вклада между факторами — это ограничение метода.
"""

from datetime import timedelta
from pathlib import Path

from prime.context import Context
from prime.checks import bad_days


def _week(ctx: Context, days) -> tuple[float, float, float] | None:
    active = [ctx.value("active_end", d) for d in days]
    payments = [ctx.value("payments_success", d) for d in days]
    revenue = [ctx.value("revenue", d) for d in days]
    if any(v is None for v in active + payments + revenue) or not sum(payments):
        return None
    a = sum(active) / len(active)
    if a <= 0:
        return None  # частота платежей при отсутствии активных подписок не определена
    return a, sum(payments) / a, sum(revenue) / sum(payments)


def decompose(ctx: Context) -> dict[str, float]:
    this_week, prev_week = ctx.week(), ctx.week(ctx.day - timedelta(days=7))
    window = this_week + prev_week
    if bad_days(ctx, window, "payments") or bad_days(ctx, window, "subscriptions"):
        return {}
    cur, prev = _week(ctx, this_week), _week(ctx, prev_week)
    if cur is None or prev is None:
        return {}
    (a1, f1, p1), (a0, f0, p0) = cur, prev
    return {
        "revenue_prev": a0 * f0 * p0,
        "active": (a1 - a0) * f0 * p0,
        "frequency": a1 * (f1 - f0) * p0,
        "price": a1 * f1 * (p1 - p0),
        "revenue_curr": a1 * f1 * p1,
    }


LABELS = {
    "revenue_prev": "Прошлые\n7 дней",
    "active": "Активные\nподписки",
    "frequency": "Платежей\nна подписку",
    "price": "Средний\nплатёж",
    "revenue_curr": "Последние\n7 дней",
}


def waterfall(factors: dict[str, float], title: str, path: Path) -> Path:
    """Каскадная диаграмма в PNG — для Telegram."""
    import matplotlib.pyplot as plt

    fig = waterfall_figure(factors, title)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    plt.close(fig)
    return path


def waterfall_figure(factors: dict[str, float], title: str):
    """Каскадная диаграмма как фигура matplotlib — для файла и для дашборда."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    steps = list(LABELS)
    bottoms, heights, colors = [], [], []
    level = factors["revenue_prev"]
    for step in steps:
        value = factors[step]
        if step in ("revenue_prev", "revenue_curr"):
            bottoms.append(0)
            heights.append(value)
            colors.append("#5b6b7f")
        else:
            bottoms.append(level if value >= 0 else level + value)
            heights.append(abs(value))
            colors.append("#2e9e5b" if value >= 0 else "#d1495b")
            level += value

    # 6×4.4 дюйма и крупные подписи: на телефоне картинка ужимается до ~360 px, мелкий шрифт не читается
    fig, ax = plt.subplots(figsize=(6, 4.4), dpi=150)
    ax.bar(range(len(steps)), heights, bottom=bottoms, color=colors, width=0.6)
    for i, step in enumerate(steps):
        value = factors[step]
        sign = "" if step in ("revenue_prev", "revenue_curr") else ("+" if value >= 0 else "−")
        if abs(value) >= 1e6:
            text = f"{sign}{abs(value) / 1e6:.2f} млн".replace(".", ",")
        elif abs(value) >= 1e3:
            text = f"{sign}{abs(value) / 1e3:.0f} тыс."
        else:
            text = f"{sign}{abs(value):.0f} ₽"
        ax.text(i, bottoms[i] + heights[i], text, ha="center", va="bottom", fontsize=11, color="#2b2b2b")
    ax.set_xticks(range(len(steps)), [LABELS[s] for s in steps], fontsize=10, color="#555555")
    low = min(b for b in bottoms if b > 0) if any(b > 0 for b in bottoms) else 0
    ax.set_ylim(low * 0.97, max(b + h for b, h in zip(bottoms, heights)) * 1.03)
    ax.set_title(title, loc="left", fontsize=12, color="#2b2b2b")
    ax.yaxis.set_visible(False)
    ax.text(1, -0.24, "ось выручки начинается не с нуля", transform=ax.transAxes,
            ha="right", fontsize=9, color="#777777")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    return fig
