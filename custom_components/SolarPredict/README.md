# SolarPredict

Motor modular de predicción de producción fotovoltaica, diseñado como un núcleo
independiente que posteriormente se integrará con Home Assistant mediante una
API REST y una integración personalizada.

## Propósito

Predecir la generación de energía de instalaciones fotovoltaicas configurables
a partir de previsiones meteorológicas, modelos físicos y —en fases futuras—
nowcasting basado en imágenes satelitales.

## Objetivos principales

- Motor de predicción desacoplado de cualquier plataforma domótica.
- Soporte de múltiples emplazamientos y sistemas fotovoltaicos.
- Abstracción de proveedores de datos (meteorología, radiación, satélite)
  para evitar dependencias rígidas con un proveedor concreto.
- Integración nativa con Home Assistant vía REST API + custom integration.
- Evaluación histórica y calibración adaptativa de las predicciones.

## Arquitectura (resumen)

El proyecto separa claramente:

- **Núcleo (`src/solarpredict`)**: motor de predicción, independiente de
  Home Assistant. Python tipado, asíncrono para E/S.
- **API REST** (futura): FastAPI exponiendo el motor.
- **`custom_components/`**: futura integración nativa de Home Assistant.
- **Proveedores**: interfaces intercambiables (Open-Meteo, CAMS, EUMETSAT…).

Ver [`docs/architecture/overview.md`](docs/architecture/overview.md).

## Stack tecnológico

| Componente | Elección |
|---|---|
| Lenguaje | Python ≥ 3.12 (desarrollado con 3.13) |
| API (futura) | FastAPI |
| Validación | Pydantic |
| Persistencia | SQLAlchemy + SQLite (PostgreSQL opcional) |
| HTTP async | HTTPX |
| Modelo FV | pvlib + NumPy |
| Tests | pytest |
| Lint/format | Ruff |
| Despliegue | Docker + Docker Compose |

Solo las dependencias necesarias para cada fase se añaden al proyecto;
la fase de fundación no instala el stack completo.

## Estado actual

**Fase: fundación.** Estructura del proyecto, entorno Python 3.13 en `.venv`,
suite de tests de humo y toolchain (pytest, Ruff) configurados. El motor de
predicción aún no está implementado.

## Fases previstas

1. Fundación del proyecto y toolchain ← **actual**
2. Configuración y dominio (sites, sistemas FV, Pydantic settings)
3. Interfaces de proveedores + primer proveedor meteorológico
4. Modelo físico FV (pvlib) y cadena de predicción
5. Persistencia (SQLAlchemy/SQLite)
6. API REST (FastAPI)
7. Integración Home Assistant
8. Fusión de predicciones y calibración adaptativa
9. Nowcasting satelital
10. Evaluación histórica y maduración hacia 1.0

Detalle en [`docs/development/roadmap.md`](docs/development/roadmap.md).

## Configuración del entorno de desarrollo

Requisitos: Python ≥ 3.12 (el proyecto usa 3.13).

```bash
# Desde la raíz del proyecto
py -3.13 -m venv .venv          # Windows
python3.13 -m venv .venv        # Linux/macOS

source .venv/Scripts/activate   # Git Bash (Windows)
source .venv/bin/activate       # Linux/macOS

pip install -e ".[dev]"
```

Copiar `.env.example` a `.env` cuando se necesiten variables locales.

## Tests

```bash
pytest                 # suite completa
ruff check .           # lint
ruff format --check .  # formato
```

Los tests nunca deben depender de servicios externos en vivo.

## Estructura de directorios

```
SolarPredict/
├── docs/
│   ├── architecture/     # Diseño del sistema
│   ├── decisions/        # ADRs (ver README local)
│   └── development/      # Roadmap y guías de desarrollo
├── src/solarpredict/     # Núcleo del motor (paquete Python)
├── tests/
│   ├── unit/
│   └── integration/
├── custom_components/    # Futura integración Home Assistant
├── scripts/              # Utilidades de desarrollo
├── data/                 # Datos generados (git-ignored)
├── .windsurf/rules/      # Reglas de ingeniería del proyecto
├── .env.example
├── pyproject.toml
└── README.md
```
