# SolarPredict — Visión general de arquitectura

## Principio rector

SolarPredict es, ante todo, un **motor de predicción independiente**. No depende
de Home Assistant ni de ningún proveedor de datos concreto. Todo lo externo se
conecta a través de contratos bien definidos.

## Capas del sistema

```
┌────────────────────────────────────────────────────────┐
│  Consumidores                                          │
│  Home Assistant (custom_components/) · REST API · CLI  │
├────────────────────────────────────────────────────────┤
│  Núcleo (src/solarpredict)                             │
│  ┌──────────────┐ ┌───────────────┐ ┌────────────────┐ │
│  │ Orquestación │ │ Modelos FV    │ │ Fusión y       │ │
│  │ de forecast  │ │ (pvlib-based) │ │ calibración    │ │
│  └──────┬───────┘ └───────┬───────┘ └───────┬────────┘ │
│  ┌──────┴─────────────────┴─────────────────┴────────┐ │
│  │        Interfaces de proveedores (puertos)        │ │
│  └──────┬──────────────┬──────────────┬──────────────┘ │
├─────────┼──────────────┼──────────────┼────────────────┤
│ Adaptadores: Open-Meteo · CAMS · EUMETSAT · otros      │
├────────────────────────────────────────────────────────┤
│ Persistencia: SQLite (vía SQLAlchemy) · PostgreSQL     │
└────────────────────────────────────────────────────────┘
```

## Componentes núcleo

- **Domain model**: `Site` (emplazamiento), `PvSystem` (módulos, inversor,
  orientación/inclinación), `Forecast` (serie temporal de potencia).
- **Provider interfaces**: puertos abstractos para datos meteorológicos,
  radiación solar e imágenes satelitales. El núcleo solo conoce los
  contratos, nunca los SDKs.
- **Physical PV model**: traduce irradiancia/meteorología a potencia AC
  (pvlib: posición solar, transposición, temperatura de célula, inversor).
- **Forecast fusion**: combina salidas de varios modelos/proveedores.
- **Adaptive calibration**: corrige sesgos sistemáticos con mediciones reales.
- **Evaluation**: compara predicciones históricas contra producción real.

## Separación motor ↔ Home Assistant

- El paquete `solarpredict` **no importa nada de Home Assistant**.
- HA accede al motor de dos formas previstas:
  1. **REST API** (FastAPI): el motor corre como servicio independiente;
     HA lo consume como sensores REST o mediante la custom integration.
  2. **Custom integration** (`custom_components/`): cliente ligero de la API,
     que expone sensores/entidades en HA.
- Esta separación permite probar, versionar y desplegar el motor por su cuenta
  (Docker), y reutilizarlo fuera de HA si hiciera falta.

## Abstracción de proveedores

- Cada tipo de dato define una interfaz (`Protocol`/ABC): p. ej.
  `WeatherProvider`, `RadiationProvider`, `SatelliteImageryProvider`.
- Los adaptadores (Open-Meteo, CAMS, EUMETSAT…) implementan la interfaz y
  traducen sus formatos al modelo de dominio.
- El núcleo selecciona proveedores por **configuración**, nunca por imports
  directos → sustituibles, combinables, mockeables en tests.
- Fallos de proveedor: degradación elegante (fallback, caché, reintentos con
  backoff), nunca crash del forecast completo si una fuente falla.

## Flujo de datos (visión)

```
config (sites/systems)
        │
        ▼
Weather/Radiation providers ──► normalización ──► PV model ──► forecast bruto
                                                              │
Satellite imagery (futuro) ──► cloud motion ──► nowcast ─────►│
                                                              ▼
                                              fusión + calibración adaptativa
                                                              │
                                            ┌─────────────────┴─────────────┐
                                            ▼                               ▼
                                     REST API / HA                    persistencia
                                                                     (histórico +
                                                                      evaluación)
```

## Nowcasting satelital (futuro)

- Fase posterior: ingesta de imágenes EUMETSAT, detección de movimiento de
  nubes (cloud motion vectors), extrapolación a horizonte de minutos-horas.
- Entra como un proveedor más (`SatelliteImageryProvider`/`NowcastProvider`),
  alimentando la fusión. No altera el núcleo.
- Dependencias pesadas de procesamiento de imagen serán **extras opcionales**
  para no inflar la instalación base.

## Multi-sitio

- El dominio modela N emplazamientos con N sistemas FV cada uno; la
  orquestación genera forecasts por `(site, system)`.
- La persistencia y la API se diseñan multi-sitio desde el inicio.

## Decisiones relevantes

Ver `docs/decisions/` (formato ADR). Las decisiones de esta fase fundacional:
src-layout, versión única en `version.py`, cero dependencias runtime hasta que
cada feature lo requiera.
