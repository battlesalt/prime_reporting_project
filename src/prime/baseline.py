"""С чем сравнивать день: похожие дни и робастная оценка «насколько необычно».

Похожие дни берутся по производственному календарю, а не просто по дню недели:
- рабочий день сравниваем с тем же днём недели среди рабочих дней (вторник — со вторниками);
- выходной или праздник — со всеми нерабочими днями. Праздничный вторник 12 июня
  сравнивается с выходными, а не с рабочими вторниками: иначе каждый праздник давал бы ложную тревогу.

Медиана и MAD устойчивы к выбросам: один сбойный день в базе почти не сдвигает порог.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import median


def day_type(day: date, nonworking: dict[date, bool]) -> str:
    off = nonworking.get(day, day.weekday() >= 5)
    if not off:
        return "working"
    return "weekend" if day.weekday() >= 5 else "holiday"


def similar_days(day: date, nonworking: dict[date, bool], weeks: int, min_days: int) -> tuple[list[date], str]:
    """Похожие дни за weeks недель до day и словесное описание группы (для сообщений)."""
    window = [day - timedelta(days=i) for i in range(1, weeks * 7 + 1)]
    kind = day_type(day, nonworking)
    working = kind == "working"
    weekday_names = ["понедельники", "вторники", "среды", "четверги", "пятницы", "субботы", "воскресенья"]

    if working:
        exact = [d for d in window if day_type(d, nonworking) == "working" and d.weekday() == day.weekday()]
        label = f"рабочие {weekday_names[day.weekday()]}"
    else:
        exact = [d for d in window if day_type(d, nonworking) != "working"]
        label = "выходные и праздники"
    if len(exact) >= min_days:
        return exact, label
    broad = [d for d in window if (day_type(d, nonworking) == "working") == working]
    return broad, "все рабочие дни" if working else label


@dataclass
class Score:
    value: float
    median: float
    z: float     # (значение − медиана) / (1,4826 × MAD)
    rel: float   # (значение − медиана) / медиана
    n: int       # сколько дней в базе


def robust_score(value: float, base: list[float], noise_floor: float = 0.0) -> Score | None:
    """noise_floor — минимальный разброс, который даёт сама случайность (см. anomalies.py).
    Без него на малых числах «5 отмен вместо обычных 2» выглядит как z = 4."""
    if not base:
        return None
    med = median(base)
    mad = median(abs(x - med) for x in base)
    # MAD бывает нулевым (все дни одинаковые) — не даём масштабу схлопнуться
    scale = max(1.4826 * mad, noise_floor, 0.02 * abs(med), 1e-9)
    rel = (value - med) / med if med else float("inf") if value else 0.0
    return Score(value=value, median=med, z=(value - med) / scale, rel=rel, n=len(base))
