"""Шапка сводки для руководителя: вердикт, главные числа, «Что делать», детали под спойлером.

Без базы и без снимка данных: контекст и метрики собраны вручную, числа — со скриншота отчёта на 22.08.2026.
"""

from datetime import date
from html.parser import HTMLParser
from types import SimpleNamespace

from prime import report


def metric(value, reliable=True):
    return {"value": value, "reliable": reliable}


def ctx(summary=None):
    settings = SimpleNamespace(timezone="UTC", summary=summary or {})
    return SimpleNamespace(settings=settings, report_date=date(2026, 8, 22), day=date(2026, 8, 21),
                           nonworking={}, fx={}, sber=None, calendar_source="api")


def metrics(**override):
    m = {
        "revenue_day": metric(2_056_921), "revenue_7d": metric(14_587_481), "revenue_prev_7d": metric(14_617_258),
        "avg_payment_day": metric(325), "failed_share_day": metric(0.045), "active_subs": metric(194_513),
        "new_subs_7d": metric(2_528), "new_subs_prev_7d": metric(2_486), "cancellations_7d": metric(1_796),
        "cancellations_prev_7d": metric(1_771), "churn_7d": metric(0.009), "expensive_share_7d": metric(0.243),
        "dau_day": metric(16_245), "stickiness": metric(0.082),
    }
    m.update(override)
    return m


OK_CHECKS = [{"name": f"c{i}", "status": "ok", "detail": "ok"} for i in range(10)]
SPIKE = {"rule": "cancellations_spike", "title": "Всплеск отмен подписок",
         "hint": "Проверьте причины отмен (cancel_reason), изменения тарифов и последние рассылки.",
         "started": date(2026, 8, 22), "days": 1, "new": True,
         "what": "14 112 отмен при обычных 251 отмен (в 56,2 раза выше обычного)"}


def head(text: str) -> str:
    return text.split("—— Детали ——")[0]


def test_normal_day_is_green_with_no_action():
    plain, html = report.format_summary(ctx(), metrics(), OK_CHECKS, {}, [], [], [])
    lines = head(plain).splitlines()
    assert lines[0] == "🟢 ПРАЙМ · 22.08.2026 — всё в норме"
    assert lines[1] == "Данные за пт 21.08 · проверки данных 10/10"
    assert "Выручка за неделю: 14,6 млн ₽ (−0,2% к прошлой)" in plain
    assert "Подписки: 194,5 тыс. · за неделю +732" in plain
    assert "Что делать: ничего, действий не требуется." in plain
    assert "Что случилось" not in plain
    # детали — прежний полный отчёт, ничего не потеряно
    assert "отмен за 7 дней: 1 796" in plain


def test_new_incident_is_red_with_rule_hint_as_action():
    plain, _ = report.format_summary(ctx(), metrics(), OK_CHECKS, {}, [], [], [SPIKE])
    assert head(plain).startswith("🔴 ПРАЙМ · 22.08.2026 — нужно внимание")
    assert "Что случилось: Всплеск отмен подписок — 14 112 отмен при обычных 251 отмен" in plain
    assert "Что делать: Проверьте причины отмен (cancel_reason)" in plain


def test_ongoing_incident_says_continues_without_new_action():
    ongoing = {**SPIKE, "new": False, "days": 2}
    plain, _ = report.format_summary(ctx(), metrics(), OK_CHECKS, {}, [], [], [ongoing])
    assert head(plain).startswith("🔴 ПРАЙМ · 22.08.2026 — инцидент продолжается")
    assert "Продолжается: Всплеск отмен подписок с 22.08 (2-й день)" in plain
    assert "Что делать: Новых действий нет" in plain


def test_data_problem_is_yellow_and_uses_configured_action():
    checks = OK_CHECKS[:7] + [{"name": "payments", "status": "fail", "detail": "платежей 48% от обычного"},
                              {"name": "sessions", "status": "fail", "detail": "сессий нет"},
                              {"name": "tx", "status": "warn", "detail": "транзакций нет"}]
    m = metrics(revenue_7d=metric(12_000_000, reliable=False), stickiness=metric(None, reliable=False))
    plain, _ = report.format_summary(ctx({"data_action": "не принимать решений по выручке."}), m, checks, {}, [], [], [])
    assert head(plain).startswith("🟡 ПРАЙМ · 22.08.2026 — данные неполные")
    assert "проверки данных 7/10" in plain
    assert "Данные: платежей 48% от обычного" in plain
    assert "Выручка за неделю: 12,0 млн ₽ ⚠️" in plain   # недостоверная метрика помечена
    assert "Активность DAU/MAU" not in head(plain)        # нет данных — строку не показываем
    assert "Что делать: Не принимать решений по выручке." in plain


def test_incident_outranks_data_problem_but_both_actions_shown():
    checks = OK_CHECKS[:9] + [{"name": "sessions", "status": "fail", "detail": "сессий нет"}]
    plain, _ = report.format_summary(ctx({"data_action": "перезагрузить сессии."}), metrics(), checks, {}, [], [], [SPIKE])
    assert head(plain).startswith("🔴")
    assert "Проверьте причины отмен" in plain and "Перезагрузить сессии." in plain


def test_external_source_failure_keeps_verdict_and_gives_no_data_action():
    checks = OK_CHECKS[:9] + [{"name": "external_fx", "status": "fail", "detail": "курсы ЦБ получить не удалось"}]
    plain, _ = report.format_summary(ctx({"data_action": "перезагрузить выгрузку."}), metrics(), checks, {}, [], [], [])
    assert head(plain).startswith("🟢 ПРАЙМ · 22.08.2026 — всё в норме")
    assert "Внешние данные: курсы ЦБ получить не удалось" in plain
    assert "Перезагрузить выгрузку" not in plain and "Что делать: ничего, действий не требуется." in plain


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.seen, self.ok = [], set(), True

    def handle_starttag(self, tag, attrs):
        self.stack.append(tag)
        self.seen.add(tag)

    def handle_endtag(self, tag):
        self.ok = self.ok and bool(self.stack) and self.stack.pop() == tag


def test_html_for_telegram_is_balanced_escaped_and_fits_limit():
    hint = "Сравните A < B & C > D"     # спецсимволы HTML в тексте не должны ломать разметку
    plain, html = report.format_summary(ctx({"dashboard_url": "https://1-2-3-4.sslip.io"}), metrics(),
                                        OK_CHECKS, {}, [], ["Проблема <данных>"] * 300, [{**SPIKE, "hint": hint}])
    parser = Tags()
    parser.feed(html)
    assert parser.ok and not parser.stack
    assert parser.seen == {"b", "blockquote"} and "<blockquote expandable>" in html
    assert "A &lt; B &amp; C &gt; D" in html
    assert len(html) <= report.TG_LIMIT          # 300 строк заметок не влезают — детали обрезаны, а не теги
    assert "…полностью — в дашборде" in html
    assert "📊 Подробно — дашборд: https://1-2-3-4.sslip.io" in plain


def test_short_numbers():
    assert report.short(14_587_481) == "14,6 млн"
    assert report.short(194_513) == "194,5 тыс."
    assert report.short(732) == "732"
