"""Constants for Deye Smart Energy Manager (DSEM)."""
from __future__ import annotations

DOMAIN = "deye_smart_energy_manager"
NAME = "Deye Smart Energy Manager"
MANUFACTURER = "DSEM"
VERSION = "0.10.7"

# ---------------------------------------------------------------------------
# Config entry data keys (entity_id mappings chosen in the config flow)
# ---------------------------------------------------------------------------
CONF_PV_POWER_ENTITY = "pv_power_entity"
CONF_GRID_POWER_ENTITY = "grid_power_entity"
CONF_LOAD_POWER_ENTITY = "load_power_entity"
CONF_BATTERY_SOC_ENTITY = "battery_soc_entity"
CONF_BATTERY_POWER_ENTITY = "battery_power_entity"
CONF_PRICE_IMPORT_ENTITY = "price_import_entity"
CONF_PV_FORECAST_ENTITY = "pv_forecast_entity"
CONF_PV_FORECAST_TOMORROW_ENTITY = "pv_forecast_tomorrow_entity"
CONF_PV_PEAK_TODAY_ENTITY = "pv_peak_today_entity"
CONF_PV_PEAK_TOMORROW_ENTITY = "pv_peak_tomorrow_entity"
CONF_ENERGY_IMPORT_ENTITY = "energy_import_entity"
CONF_ENERGY_EXPORT_ENTITY = "energy_export_entity"
CONF_EV_STATE_ENTITY = "ev_state_entity"
CONF_EV_DISCHARGE_MAX_W = "ev_discharge_max_w"
CONF_EV_DETECT_W = "ev_detect_w"
CONF_EV_CURRENT_ENTITY = "ev_charge_current_entity"
CONF_EV_POWER_ENTITY = "ev_power_entity"
CONF_EV_METER_ENTITY = "ev_meter_entity"
CONF_EV_LOAD_ENTITY = "ev_load_entity"

# Runtime flag (dashboard switch): OFF degrades the price-arbitrage
# strategies (cost/economic) to pure self-consumption planning.
DEFAULT_ARBITRAGE_ENABLED = True

# ---------------------------------------------------------------------------
# Options keys (physical/optimizer parameters)
# ---------------------------------------------------------------------------
CONF_BATTERY_USABLE_KWH = "battery_usable_kwh"
CONF_SOC_MIN_PCT = "soc_min_pct"
CONF_SOC_MAX_PCT = "soc_max_pct"
CONF_RESERVE_SOC_PCT = "reserve_soc_pct"
CONF_BACKUP_RESERVE_PCT = "backup_reserve_pct"
CONF_MAX_CHARGE_W = "max_charge_w"
CONF_MAX_DISCHARGE_W = "max_discharge_w"
CONF_CHARGE_EFFICIENCY = "charge_efficiency"
CONF_DISCHARGE_EFFICIENCY = "discharge_efficiency"
CONF_DEGRADATION_EUR_KWH = "degradation_eur_kwh"
CONF_HORIZON_HOURS = "horizon_hours"
CONF_STEP_MINUTES = "step_minutes"
CONF_OPTIMIZE_INTERVAL_MIN = "optimize_interval_min"
CONF_EXPORT_PRICE_EUR_KWH = "export_price_eur_kwh"
CONF_MODE = "mode"
CONF_ENABLE_CONTROL = "enable_control"
CONF_GRID_CHARGE_SWITCH_ENTITY = "grid_charge_switch_entity"
CONF_GRID_CHARGE_CURRENT_ENTITY = "grid_charge_current_entity"
CONF_PVPC_AUTOMATION_ENTITY = "pvpc_automation_entity"
CONF_PV_LIMIT_NUMBER_ENTITY = "pv_limit_number_entity"
CONF_PV_RATED_W = "pv_rated_w"
CONF_LOAD_PROFILE_QUANTILE = "load_profile_quantile"
CONF_PV_HEADROOM_ENABLED = "pv_headroom_enabled"

# InfluxDB hourly price source (optional; uses the influxdb config entry)
CONF_INFLUX_PRICES_ENABLED = "influx_prices_enabled"
CONF_INFLUX_BUCKET = "influx_bucket"
CONF_INFLUX_URL = "influx_url"
CONF_INFLUX_TOKEN = "influx_token"
CONF_INFLUX_ORG = "influx_org"
CONF_INFLUX_VERIFY_SSL = "influx_verify_ssl"
CONF_INFLUX_TAG_KEY = "influx_tag_key"
CONF_INFLUX_IMPORT_MEASUREMENT = "influx_import_measurement"
CONF_INFLUX_IMPORT_FIELD = "influx_import_field"
CONF_INFLUX_IMPORT_TAG = "influx_import_tag"
CONF_INFLUX_EXPORT_MEASUREMENT = "influx_export_measurement"
CONF_INFLUX_EXPORT_FIELD = "influx_export_field"
CONF_INFLUX_EXPORT_TAG = "influx_export_tag"

# Real schema of the ree_indicators bucket (verified via Data Explorer):
#   _measurement=electricity_price, _field=precio_kwh,
#   tag source=ree, tag tipo=consumo|excedentes
DEFAULT_INFLUX_BUCKET = "ree_indicators"
DEFAULT_INFLUX_TAG_KEY = "tipo"
DEFAULT_INFLUX_IMPORT_MEASUREMENT = "electricity_price"
DEFAULT_INFLUX_IMPORT_FIELD = "precio_kwh"
DEFAULT_INFLUX_IMPORT_TAG = "consumo"
DEFAULT_INFLUX_EXPORT_MEASUREMENT = "electricity_price"
DEFAULT_INFLUX_EXPORT_FIELD = "precio_kwh"
DEFAULT_INFLUX_EXPORT_TAG = "excedentes"

# ---------------------------------------------------------------------------
# Operating modes
# ---------------------------------------------------------------------------
MODE_AUTO = "auto"
MODE_SHADOW = "shadow"
MODE_SOLAR_PRIORITY = "solar_priority"
MODE_ECONOMIC = "economic"
MODE_BACKUP = "backup"
MODE_TARGET_SOC = "target_soc"
MODE_AUTO_EXPORT = "auto_export"  # executor that allows grid export
MODE_MANUAL = "manual"
MODE_SAFE = "safe"

MODES: tuple[str, ...] = (
    MODE_SHADOW,
    MODE_MANUAL,
    MODE_SAFE,
    MODE_SOLAR_PRIORITY,
    MODE_ECONOMIC,
    MODE_BACKUP,
    MODE_TARGET_SOC,
    MODE_AUTO,
    MODE_AUTO_EXPORT,
)

# Modes allowed to issue control orders (still require CONF_ENABLE_CONTROL)
CONTROL_MODES: frozenset[str] = frozenset(
    {MODE_AUTO, MODE_AUTO_EXPORT, MODE_SOLAR_PRIORITY, MODE_ECONOMIC,
     MODE_BACKUP, MODE_TARGET_SOC}
)

DEFAULT_MODE = MODE_SHADOW

# ---------------------------------------------------------------------------
# Defaults audited on GTS Solutions (see docs/ENTITY_AUDIT.md)
# ---------------------------------------------------------------------------
DEFAULT_PV_POWER_ENTITY = (
    "sensor.garaje_deye_sun_15k_sg05lp3_eu_sm2_microinverter_power"
)
DEFAULT_GRID_POWER_ENTITY = "sensor.deye_sun_15k_sg05lp3_eu_sm2_external_power"
DEFAULT_LOAD_POWER_ENTITY = "sensor.deye_sun_15k_sg05lp3_eu_sm2_load_ups_power"
DEFAULT_BATTERY_SOC_ENTITY = "sensor.deye_sun_15k_sg05lp3_eu_sm2_battery"
DEFAULT_BATTERY_POWER_ENTITY = "sensor.deye_sun_15k_sg05lp3_eu_sm2_battery_power"
DEFAULT_PRICE_IMPORT_ENTITY = "sensor.esios_pvpc"
DEFAULT_PV_FORECAST_ENTITY = "sensor.energy_production_today"
DEFAULT_PV_FORECAST_TOMORROW_ENTITY = "sensor.energy_production_tomorrow"
DEFAULT_PV_PEAK_TODAY_ENTITY = "sensor.power_highest_peak_time_today"
DEFAULT_PV_PEAK_TOMORROW_ENTITY = "sensor.power_highest_peak_time_tomorrow"
DEFAULT_ENERGY_IMPORT_ENTITY = (
    "sensor.deye_sun_15k_sg05lp3_eu_sm2_total_energy_import"
)
DEFAULT_ENERGY_EXPORT_ENTITY = (
    "sensor.deye_sun_15k_sg05lp3_eu_sm2_total_energy_export"
)
DEFAULT_GRID_CHARGE_SWITCH_ENTITY = (
    "switch.deye_sun_15k_sg05lp3_eu_sm2_battery_grid_charging"
)
# Legacy PVPC automation that also writes the grid-charging switch;
# DSEM suspends it automatically while an executor mode is active.
DEFAULT_PVPC_AUTOMATION_ENTITY = (
    "automation.pvpc_carga_bateria_deye_en_horas_baratas"
)
# EV charger (dé EV Charger via tuya_local — power is estimated as
# charge_current_A x EV_VOLTAGE when state == charging, unless a real
# power sensor is configured in ev_power_entity — preferred, since the
# charger is three-phase and the amps x voltage estimate under-reads)
DEFAULT_EV_STATE_ENTITY = "sensor.de_ev_charger_estado"
DEFAULT_EV_CURRENT_ENTITY = "number.de_ev_charger_charge_current"
DEFAULT_EV_POWER_ENTITY = "sensor.garaje_de_ev_charger_cargador_ve_potencia"
DEFAULT_EV_VOLTAGE = 230.0
# While an EV session is active the governing TOU window lets the
# battery feed the node (house+EV) up to this cap — 0 disables.
DEFAULT_EV_DISCHARGE_MAX_W = 5000.0
# Residual EV detection (fallback while the Tuya EVSE telemetry lies):
# the Fronius Smart Meter measures only the house branch, so
# load_power(Deye) − meter(Fronius) = loads outside its scope = EV +
# aerotermia. A sustained residual above this threshold marks an EV
# session. On-grid only — while islanded the EV feeds from the feeder
# and is invisible in load_power.
DEFAULT_EV_METER_ENTITY = (
    "sensor.froniussolarnet_importacion_de_la_red_electrica"
)
# Total Load-bus power for the residual — NOT the configured
# load_power_entity, which here is the UPS sub-branch (house only);
# the EVSE hangs off the main Load bus.
DEFAULT_EV_LOAD_ENTITY = (
    "sensor.deye_sun_15k_sg05lp3_eu_sm2_load_power"
)
DEFAULT_EV_DETECT_W = 1500.0

# Grid-quality fault sensor (template binary_sensor fed by the
# Fronius Smart Meter phase voltages): while ON the off_grid guard
# forces island mode — a degraded utility neutral unbalances the
# phase-to-neutral voltages and trips the EVSE earth monitor
# (incident 30-11). Falls back to this entity when the option was
# never persisted.
CONF_GRID_FAULT_ENTITY = "grid_fault_entity"
DEFAULT_GRID_FAULT_ENTITY = "binary_sensor.incidencia_neutro"

# PV curtailment (Fronius Symo 8.2-3-M AC-coupled to the Deye GEN port).
# The core ``fronius`` integration exposes the SunSpec ``AC power limit``
# (WMaxLimPct/WMaxLim_Ena) as a ``number`` entity once "Data output via
# Modbus" = TCP is enabled on the Datamanager. Leave the option empty to
# autodetect the single ``number`` entity on the fronius platform.
DEFAULT_PV_LIMIT_NUMBER_ENTITY = ""
# Symo 8.2-3-M nominal AC output — converts the % cap into watts.
DEFAULT_PV_RATED_W = 8200.0

# Grid-charge current (Deye ``Battery Grid Charging Current`` number).
# The charge switch only gates permission — the inverter then charges
# at this fixed current, so a slot asking for a ~50 W reserve top-up
# still pulled ~1.4 kW at the default 28 A (live 2026-12-01). The
# ``charge_current`` guard converts the slot's ``battery_power_w``
# into amps at the live battery voltage while the slot is
# ``charge_grid`` and restores the default when it no longer owns the
# value. Autodetected from the entity prefix; this option overrides.
DEFAULT_GRID_CHARGE_CURRENT_ENTITY = ""
# Restored current when control leaves ``charge_grid`` or deactivates.
DEFAULT_GRID_CHARGE_CURRENT_A = 28.0
# Fallback battery voltage for the W→A conversion when the voltage
# sensor is missing.
DEFAULT_BATT_NOMINAL_V = 53.0

# ---------------------------------------------------------------------------
# Parameter defaults (see docs/CONFIGURATION.md)
# ---------------------------------------------------------------------------
# Calibrated against 7 days of real statistics (docs/VALIDATION.md):
# usable ~33 kWh/100% SOC, real SOC floor 35%, observed charge
# -4.1 kW / discharge +3.3 kW hourly means.
DEFAULT_BATTERY_USABLE_KWH = 33.0
DEFAULT_SOC_MIN_PCT = 30.0
DEFAULT_SOC_MAX_PCT = 95.0
DEFAULT_RESERVE_SOC_PCT = 35.0
DEFAULT_BACKUP_RESERVE_PCT = 80.0
DEFAULT_MAX_CHARGE_W = 4500.0
DEFAULT_MAX_DISCHARGE_W = 4000.0
DEFAULT_CHARGE_EFFICIENCY = 0.95
DEFAULT_DISCHARGE_EFFICIENCY = 0.95
DEFAULT_DEGRADATION_EUR_KWH = 0.02
DEFAULT_HORIZON_HOURS = 24
DEFAULT_STEP_MINUTES = 60
DEFAULT_OPTIMIZE_INTERVAL_MIN = 15
DEFAULT_EXPORT_PRICE_EUR_KWH = 0.14
DEFAULT_LOAD_PROFILE_QUANTILE = 0.70
DEFAULT_PV_HEADROOM_ENABLED = True

# Coordinator
UPDATE_INTERVAL_S = 60
MAX_SNAPSHOT_AGE_S = 900

# SOC-target mode entities (runtime store in hass.data, see targets.py)
DEFAULT_TARGET_SOC_PCT = 80.0
DEFAULT_TARGET_TIME = "07:00"
