"""С каким каналом привлечения связан всплеск отмен.

Вход — отмены дня по каналам и обычный уровень канала (среднее в день за channel_base_days дней до него).
Главный канал — тот, у кого больше всего лишних отмен: отмен дня минус обычный уровень. Доля
от всех отмен дня тоже показывается, но выбирают не по ней: крупный канал и в обычный день даёт
большую долю, а вопрос — откуда взялся прирост.

Подписки, у владельца которых канал не записан, — отдельная строка «без канала»: она всегда
называется, если такие отмены есть, чтобы сумма по каналам сходилась с общим числом отмен.
"""

import pandas as pd

NO_CHANNEL = "без канала"


def _n(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def _share(x: float) -> str:
    return f"{x:.0%}" if x >= 0.1 else f"{x:.1%}".replace(".", ",")


def explain(frame: pd.DataFrame | None) -> dict | None:
    """{'top': канал, 'why': строка для сводки, 'lines': строки для алёрта} или None, если сказать нечего."""
    if frame is None or frame.empty or frame["day_n"].sum() == 0:
        return None
    data = frame.assign(extra=frame["day_n"] - frame["base_per_day"]).sort_values("extra", ascending=False)
    total = int(data["day_n"].sum())
    top = data.iloc[0]
    top_share = top["day_n"] / total
    why = (f"{top['channel']} — {_n(top['day_n'])} из {_n(total)} отмен ({_share(top_share)}), "
           f"обычно ~{_n(top['base_per_day'])} в день")

    lines = [f"По каналам привлечения (всего {_n(total)} отмен; обычно в день):"]
    for row in data.head(3).itertuples():
        lines.append(f"• {row.channel}: {_n(row.day_n)} ({_share(row.day_n / total)}; ~{_n(row.base_per_day)})")
    missing = data[data["channel"] == NO_CHANNEL]
    if not missing.empty and missing.iloc[0]["channel"] not in set(data.head(3)["channel"]):
        row = missing.iloc[0]
        lines.append(f"• {NO_CHANNEL}: {_n(row['day_n'])} ({_share(row['day_n'] / total)}; ~{_n(row['base_per_day'])})")
    if not missing.empty:
        why += f"; без канала — {_n(missing.iloc[0]['day_n'])}"
    lines.append(f"Основной прирост — канал {top['channel']}.")
    return {"top": top["channel"], "why": why, "lines": lines}
