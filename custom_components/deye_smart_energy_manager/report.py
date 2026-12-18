"""Comparative reports: reality (manual) vs the shadow counterfactual (auto).

Reads ``shadow_hourly.jsonl`` (written by ``shadow.py`` while the mode is
non-executor) and produces a Markdown report per period — weekly or
monthly — comparing what actually happened against what the Auto
(sin vertido) executor would have done, energetically and economically.

``aggregate_hours``/``render_markdown`` are pure functions so the
aggregation stays unit-testable without Home Assistant.
"""
from __future__ import annotations

import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .shadow import SHADOW_HOURLY_FILE

_LOGGER = logging.getLogger(__name__)

REPORT_DIR = "reports"

PERIODS = (
    "last_week",
    "this_week",
    "last_month",
    "this_month",
    "last_7_days",
    "last_30_days",
)

_ACTION_ES = {
    "charge_pv": "Cargar desde FV",
    "charge_grid": "Cargar desde red",
    "discharge": "Descargar a la casa",
    "import": "Importar (batería retenida)",
    "export": "Exportar",
    "idle": "En espera",
    "hold": "Reservar batería",
    "no_plan": "Sin plan",
}


def period_bounds(
    period: str, now: datetime
) -> tuple[datetime, datetime, str]:
    """Resolve a named period to [start, end) local datetimes + label."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "this_week":
        start = today - timedelta(days=today.weekday())
        return start, now, f"semana {start.isocalendar().year}-W{start.isocalendar().week:02d} (en curso)"
    if period == "last_week":
        end = today - timedelta(days=today.weekday())
        start = end - timedelta(days=7)
        return start, end, f"semana {start.isocalendar().year}-W{start.isocalendar().week:02d}"
    if period == "this_month":
        start = today.replace(day=1)
        return start, now, f"{start.year}-{start.month:02d} (en curso)"
    if period == "last_month":
        end = today.replace(day=1)
        start = (end - timedelta(days=1)).replace(day=1)
        return start, end, f"{start.year}-{start.month:02d}"
    if period == "last_30_days":
        return now - timedelta(days=30), now, "últimos 30 días"
    return now - timedelta(days=7), now, "últimos 7 días"


def aggregate_hours(hours: list[dict]) -> dict:
    """Aggregate hourly shadow records into period totals (pure)."""
    totals = {
        "n_hours": 0,
        "n_ticks": 0,
        "rimp_kwh": 0.0,
        "rexp_kwh": 0.0,
        "rchg_kwh": 0.0,
        "rdis_kwh": 0.0,
        "pimp_kwh": 0.0,
        "pexp_kwh": 0.0,
        "pchg_kwh": 0.0,
        "pdis_kwh": 0.0,
        "cost_real": 0.0,
        "cost_pred": 0.0,
        "cost_missing_hours": 0,
        "actions": defaultdict(int),
        "modes": defaultdict(int),
        "err_sum": 0.0,
        "err_n": 0,
    }
    days: dict[str, dict] = {}

    for h in hours:
        n = int(h.get("n") or 0)
        totals["n_hours"] += 1
        totals["n_ticks"] += n
        totals["modes"][h.get("mode") or "?"] += 1
        for action, cnt in (h.get("a") or {}).items():
            totals["actions"][action] += int(cnt)

        rimp = float(h.get("rimp_wh") or 0.0) / 1000.0
        rexp = float(h.get("rexp_wh") or 0.0) / 1000.0
        rchg = float(h.get("rchg_wh") or 0.0) / 1000.0
        rdis = float(h.get("rdis_wh") or 0.0) / 1000.0
        pimp = float(h.get("pimp_wh") or 0.0) / 1000.0
        pexp = float(h.get("pexp_wh") or 0.0) / 1000.0
        pchg = float(h.get("pchg_wh") or 0.0) / 1000.0
        pdis = float(h.get("pdis_wh") or 0.0) / 1000.0

        price = h.get("p")
        xp = h.get("xp")
        cost_real = cost_pred = None
        if price is not None:
            cost_real = rimp * price - rexp * (xp or 0.0)
            cost_pred = pimp * price - pexp * (xp or 0.0)
            totals["cost_real"] += cost_real
            totals["cost_pred"] += cost_pred
        else:
            totals["cost_missing_hours"] += 1

        totals["rimp_kwh"] += rimp
        totals["rexp_kwh"] += rexp
        totals["rchg_kwh"] += rchg
        totals["rdis_kwh"] += rdis
        totals["pimp_kwh"] += pimp
        totals["pexp_kwh"] += pexp
        totals["pchg_kwh"] += pchg
        totals["pdis_kwh"] += pdis
        if h.get("err_w") is not None and n:
            totals["err_sum"] += float(h["err_w"]) * n
            totals["err_n"] += n

        day = str(h.get("h", ""))[:10]
        d = days.setdefault(day, {
            "n": 0, "rimp": 0.0, "rexp": 0.0, "rchg": 0.0, "rdis": 0.0,
            "pimp": 0.0, "pexp": 0.0, "pchg": 0.0, "pdis": 0.0,
            "cost_real": 0.0, "cost_pred": 0.0, "cost_n": 0,
        })
        d["n"] += 1
        for key, val in (
            ("rimp", rimp), ("rexp", rexp), ("rchg", rchg), ("rdis", rdis),
            ("pimp", pimp), ("pexp", pexp), ("pchg", pchg), ("pdis", pdis),
        ):
            d[key] += val
        if cost_real is not None:
            d["cost_real"] += cost_real
            d["cost_pred"] += cost_pred
            d["cost_n"] += 1

    totals["actions"] = dict(totals["actions"])
    totals["modes"] = dict(totals["modes"])
    totals["mae_w"] = (
        round(totals.pop("err_sum") / totals.pop("err_n"), 0)
        if totals["err_n"] else None
    )
    totals.pop("err_sum", None)
    totals.pop("err_n", None)
    return {"totals": totals, "days": days}


def _f(v: float | None, nd: int = 2) -> str:
    return f"{v:.{nd}f}" if isinstance(v, (int, float)) else "—"


def render_markdown(agg: dict, label: str, start: datetime,
                    end: datetime, generated: datetime) -> str:
    """Render the comparative report in Spanish Markdown (pure)."""
    t = agg["totals"]
    delta_cost = t["cost_real"] - t["cost_pred"]
    delta_imp = t["rimp_kwh"] - t["pimp_kwh"]
    modes = ", ".join(f"{m} ({h}h)" for m, h in
                      sorted(t["modes"].items(), key=lambda kv: -kv[1]))
    lines = [
        f"# Informe comparativo DSEM — {label}",
        "",
        f"- Generado: {generated:%Y-%m-%d %H:%M}",
        f"- Periodo: {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M}",
        f"- Modo real durante el periodo: {modes or '—'}",
        f"- Horas cubiertas: {t['n_hours']} ({t['n_ticks']} muestras)",
        "",
        "## Resumen",
        "",
        "| Métrica | Real (modo actual) | Previsto (Auto sin vertido) | Diferencia |",
        "|---|---:|---:|---:|",
        f"| Energía importada (kWh) | {_f(t['rimp_kwh'],1)} | {_f(t['pimp_kwh'],1)} | {_f(delta_imp,1)} |",
        f"| Energía exportada (kWh) | {_f(t['rexp_kwh'],1)} | {_f(t['pexp_kwh'],1)} | {_f(t['rexp_kwh']-t['pexp_kwh'],1)} |",
        f"| Carga de batería (kWh) | {_f(t['rchg_kwh'],1)} | {_f(t['pchg_kwh'],1)} | {_f(t['rchg_kwh']-t['pchg_kwh'],1)} |",
        f"| Descarga de batería (kWh) | {_f(t['rdis_kwh'],1)} | {_f(t['pdis_kwh'],1)} | {_f(t['rdis_kwh']-t['pdis_kwh'],1)} |",
        f"| Coste de energía (€) | {_f(t['cost_real'])} | {_f(t['cost_pred'])} | {_f(delta_cost)} |",
        "",
    ]
    if delta_cost > 0:
        lines.append(
            f"> **Auto sin vertido habría ahorrado ≈ {delta_cost:.2f} €** "
            "en el periodo (coste previsto menor que el real)."
        )
    elif delta_cost < 0:
        lines.append(
            f"> El coste real fue ≈ {abs(delta_cost):.2f} € **menor** que "
            "lo previsto para Auto — revisar el detalle diario."
        )
    lines += [
        "",
        "## Detalle por día",
        "",
        "| Día | Import real | Import prev | Export real | Export prev | Carga bat R/P | Descarga bat R/P | € real | € prev |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for day in sorted(agg["days"]):
        d = agg["days"][day]
        lines.append(
            f"| {day} | {d['rimp']:.1f} | {d['pimp']:.1f} | "
            f"{d['rexp']:.1f} | {d['pexp']:.1f} | "
            f"{d['rchg']:.1f}/{d['pchg']:.1f} | {d['rdis']:.1f}/{d['pdis']:.1f} | "
            f"{d['cost_real']:.2f} | {d['cost_pred']:.2f} |"
        )
    lines += [
        "",
        "## Acciones que Auto habría ejecutado",
        "",
    ]
    if t["actions"]:
        lines += ["| Acción | Horas |", "|---|---:|"]
        for action, ticks in sorted(
            t["actions"].items(), key=lambda kv: -kv[1]
        ):
            lines.append(
                f"| {_ACTION_ES.get(action, action)} ({action}) | "
                f"{ticks / 60.0:.1f} |"
            )
    else:
        lines.append("_Sin datos._")
    if t["cost_missing_hours"]:
        lines += [
            "",
            f"> {t['cost_missing_hours']} h sin precio — su coste no "
            "está incluido en los totales €.",
        ]
    lines += [
        "",
        "## Alcance del contrafactual",
        "",
        "- La previsión corresponde a «qué haría Auto desde el mismo "
        "estado real cada hora» (replanificación horaria sobre el SOC "
        "real). No reproduce la trayectoria de una batería virtual a lo "
        "largo de días.",
        "- La potencia prevista del slot se asume constante dentro de "
        "cada hora.",
        "- Escrituras estáticas de Auto (configuración zero-export, "
        "umbrales GEN, tabla TOU) no se modelan como energía — solo "
        "constan en el campo `w` de cada hora.",
    ]
    if t["mae_w"] is not None:
        lines.append(
            f"- Error medio |previsto − real| de potencia de red: "
            f"{t['mae_w']:.0f} W."
        )
    lines.append("")
    return "\n".join(lines)


def _load_hours(path: str) -> list[dict]:
    """Read the hourly JSONL file (executor-job safe)."""
    if not os.path.exists(path):
        return []
    out = []
    for suffix in ("", ".1"):  # rotated file first (older), then current
        p = path + suffix if suffix else path
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except (TypeError, ValueError):
                    continue
    return out


def _write_report(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


async def async_generate_shadow_report(
    hass: HomeAssistant, entry, coordinator, period: str = "last_week"
) -> tuple[str | None, dict]:
    """Generate the Markdown comparative report for a named period.

    Returns (path, summary). The summary is also stored on the
    coordinator for the ``shadow_report`` sensor. Never raises.
    """
    try:
        now = dt_util.now()
        start, end, label = period_bounds(period, now)
        path = hass.config.path(DOMAIN, SHADOW_HOURLY_FILE)
        hours = await hass.async_add_executor_job(_load_hours, path)
        in_period = []
        for h in hours:
            try:
                ts = datetime.fromisoformat(str(h.get("h", "")))
            except (TypeError, ValueError):
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=start.tzinfo)
            if start <= ts < end:
                in_period.append(h)
        if not in_period:
            _LOGGER.info(
                "DSEM shadow report %s: sin datos horarios en el periodo",
                period,
            )
            return None, {"period": period, "status": "no_data"}

        agg = aggregate_hours(in_period)
        text = render_markdown(agg, label, start, end, now)
        fname = (
            f"informe_semanal_{start.isocalendar().year}-W{start.isocalendar().week:02d}.md"
            if "week" in period or "semana" in label
            else f"informe_mensual_{start.year}-{start.month:02d}.md"
        )
        if period in ("last_7_days", "last_30_days"):
            fname = f"informe_{period}_{end:%Y-%m-%d}.md"
        rpath = hass.config.path(DOMAIN, REPORT_DIR, fname)
        await hass.async_add_executor_job(_write_report, rpath, text)

        t = agg["totals"]
        summary = {
            "period": period,
            "label": label,
            "status": "ok",
            "generated_at": now.isoformat(),
            "report_path": rpath,
            "n_hours": t["n_hours"],
            "cost_real_eur": round(t["cost_real"], 2),
            "cost_pred_eur": round(t["cost_pred"], 2),
            "delta_cost_eur": round(t["cost_real"] - t["cost_pred"], 2),
            "import_real_kwh": round(t["rimp_kwh"], 1),
            "import_pred_kwh": round(t["pimp_kwh"], 1),
            "export_real_kwh": round(t["rexp_kwh"], 1),
            "export_pred_kwh": round(t["pexp_kwh"], 1),
            "actions_hours": {
                a: round(c / 60.0, 1) for a, c in t["actions"].items()
            },
        }
        coordinator.shadow_report = summary
        _LOGGER.info(
            "DSEM shadow report %s -> %s (Δ %.2f €)",
            period, rpath, summary["delta_cost_eur"],
        )
        return rpath, summary
    except Exception as err:  # noqa: BLE001 — reporting must not break updates
        _LOGGER.warning("DSEM shadow report error: %s", err)
        return None, {"period": period, "status": f"error: {err}"}
