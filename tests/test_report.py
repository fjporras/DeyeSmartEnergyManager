"""Unit tests for the shadow-report aggregation (report.py)."""
from __future__ import annotations

from datetime import datetime, timezone

from dsem import report

TZ = timezone.utc


def _hour(day: str, hour: int, **kw) -> dict:
    rec = {
        "h": f"2026-12-{day}T{hour:02d}:00:00",
        "mode": "manual",
        "n": 60,
        "a": {"import": 60},
        "rimp_wh": 0.0,
        "rexp_wh": 0.0,
        "rchg_wh": 0.0,
        "rdis_wh": 0.0,
        "pimp_wh": 0.0,
        "pexp_wh": 0.0,
        "pchg_wh": 0.0,
        "pdis_wh": 0.0,
        "p": 0.10,
        "xp": 0.14,
        "err_w": 100,
    }
    rec.update(kw)
    return rec


def test_aggregate_totals_and_costs():
    hours = [
        # real: 2 kWh import; pred: 1 kWh import — price 0.10 €/kWh
        _hour("10", 3, rimp_wh=2000, pimp_wh=1000),
        # real: 1 kWh export; pred: 0.5 kWh export — xp 0.14
        _hour("10", 12, rexp_wh=1000, pexp_wh=500,
              a={"export": 60}),
    ]
    agg = report.aggregate_hours(hours)
    t = agg["totals"]
    assert t["n_hours"] == 2
    assert t["rimp_kwh"] == 2.0
    assert t["pimp_kwh"] == 1.0
    assert t["rexp_kwh"] == 1.0
    assert t["pexp_kwh"] == 0.5
    # real: 2*0.10 - 1*0.14 = 0.06 ; pred: 1*0.10 - 0.5*0.14 = 0.03
    assert abs(t["cost_real"] - 0.06) < 1e-9
    assert abs(t["cost_pred"] - 0.03) < 1e-9
    assert t["actions"] == {"import": 60, "export": 60}
    assert t["mae_w"] == 100
    assert "2026-12-10" in agg["days"]


def test_aggregate_missing_price_hours():
    hours = [_hour("11", 5, p=None, rimp_wh=500)]
    agg = report.aggregate_hours(hours)
    assert agg["totals"]["cost_missing_hours"] == 1
    assert agg["totals"]["cost_real"] == 0.0


def test_aggregate_day_breakdown():
    hours = [
        _hour("10", 1, rimp_wh=1000),
        _hour("10", 2, rimp_wh=1000),
        _hour("11", 1, rimp_wh=500),
    ]
    agg = report.aggregate_hours(hours)
    assert agg["days"]["2026-12-10"]["rimp"] == 2.0
    assert agg["days"]["2026-12-11"]["rimp"] == 0.5


def test_period_bounds_last_week():
    # Friday 2026-12-18 → last week = Mon 07-12 .. Mon 14-12
    now = datetime(2026, 12, 18, 15, 30, tzinfo=TZ)
    start, end, label = report.period_bounds("last_week", now)
    assert (start.year, start.month, start.day) == (2026, 12, 7)
    assert (end.year, end.month, end.day) == (2026, 12, 14)
    assert "W50" in label


def test_period_bounds_last_month():
    now = datetime(2026, 12, 18, 15, 30, tzinfo=TZ)
    start, end, _ = report.period_bounds("last_month", now)
    assert (start.year, start.month, start.day) == (2026, 11, 1)
    assert (end.year, end.month, end.day) == (2026, 12, 1)


def test_render_markdown_contains_key_sections():
    hours = [_hour("10", 3, rimp_wh=2000, pimp_wh=1000)]
    agg = report.aggregate_hours(hours)
    md = report.render_markdown(
        agg,
        "semana 2026-W50",
        datetime(2026, 12, 7, tzinfo=TZ),
        datetime(2026, 12, 14, tzinfo=TZ),
        datetime(2026, 12, 15, 9, 0, tzinfo=TZ),
    )
    assert "# Informe comparativo DSEM" in md
    assert "## Resumen" in md
    assert "## Detalle por día" in md
    assert "## Acciones que Auto habría ejecutado" in md
    assert "2026-12-10" in md
