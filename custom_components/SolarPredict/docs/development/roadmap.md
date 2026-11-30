# Roadmap — SolarPredict hacia 1.0

Estado por fase. Cada fase es una tarea controlada con alcance, validación y
documentación propios. No se anticipan fases.

## Fase 0 — Fundación ✅ (en curso)

- Entorno Python 3.13 + `.venv`
- Estructura src-layout, `pyproject.toml`, toolchain (pytest, Ruff, mypy config)
- Documentación base y reglas de ingeniería

## Fase 1 — Dominio y configuración

- Modelos Pydantic: `Site`, `PvSystem`, `ModuleSpec`, `InverterSpec`,
  `ForecastSettings`
- Carga de configuración (YAML/env), validación, multi-sitio
- Logging estructurado

## Fase 2 — Abstracción de proveedores

- `Protocol`/`ABC` de `WeatherProvider`, `RadiationProvider`
- Registro/fábrica de proveedores por configuración
- Manejo de errores: timeouts, reintentos, fallback, validación de datos
- Tests con providers mockeados

## Fase 3 — Primer proveedor + modelo FV

- Cliente Open-Meteo (HTTPX async)
- Cadena pvlib: posición solar → irradiancia en plano → temperatura → AC power
- Forecast horario para el horizonte meteorológico
- ADRs: elección de pvlib, esquema de normalización de datos

## Fase 4 — Persistencia

- SQLAlchemy + SQLite: sites, sistemas, forecasts emitidos, mediciones reales
- Migraciones (alembic) si el esquema lo requiere
- Almacenamiento de predicciones para evaluación posterior

## Fase 5 — API REST (FastAPI)

- Endpoints: estado, forecast por site/system, configuración read-only
- Validación de entrada, manejo de errores uniforme
- Docker + docker-compose

## Fase 6 — Integración Home Assistant

- `custom_components/solarpredict`: config flow, cliente API, sensores
  (potencia ahora, energía hoy/mañana, serie forecast)
- hacs.json / documentación de instalación

## Fase 7 — Fusión y calibración adaptativa

- Segundo proveedor (CAMS Radiation) para fusión
- Calibración contra producción real (corrección de sesgo, factores por hora)
- Métricas de error (MAE, nRMSE, bias)

## Fase 8 — Nowcasting satelital

- Ingesta EUMETSAT, cloud motion vectors, nowcast de corto alcance
- Integración en la fusión como proveedor adicional
- Dependencias de imagen como extras opcionales

## Fase 9 — Evaluación histórica y 1.0

- Backtesting continuo, dashboards de precisión
- PostgreSQL opcional, hardening, docs de operación
- Criterios de salida 1.0: API estable, integración HA estable, precisión
  documentada sobre periodo de referencia
